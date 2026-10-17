"""Ordered batched delivery and atomic import queueing, with local HTTP and SQLite fakes."""

import asyncio
import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from ppma_bridge.sdk import AppRuntime, ImportItem, ManualClock, ToolCall
from ppma_bridge.sdk.store import Store
from pydantic import ValidationError

from ppma_contracts.envelope import Message, ResourceRef
from ppma_contracts.ingest import IngestResult

pytestmark = pytest.mark.anyio
RuntimeFactory = Callable[[Path], AppRuntime]


def items(count: int, clock: ManualClock) -> list[ImportItem]:
    return [
        ImportItem(
            type="demo.thing_happened",
            payload={"name": str(i), "kcal": i},
            occurred_at=clock.now() - timedelta(days=count - i),
        )
        for i in range(count)
    ]


def posted_batches(backend: Any) -> list[list[dict[str, Any]]]:
    return [
        json.loads(request.content)["messages"]
        for request in backend.requests
        if request.url.path.endswith("/messages")
    ]


async def test_250_historical_items_need_three_posts_in_queue_order(
    runtime: AppRuntime,
    backend: Any,
    clock: ManualClock,
) -> None:
    historical = items(250, clock)
    session = await runtime.emit_import("history", historical)
    assert await runtime.deliver_outbox() == 252
    batches = posted_batches(backend)
    assert [len(batch) for batch in batches] == [100, 100, 52]
    actual = [message for batch in batches for message in batch]
    assert [message["id"] for message in actual] == [message.id for message in session.messages]
    assert {message["correlation_id"] for message in actual} == {session.import_id}
    assert actual[0]["payload"] == {
        "import_id": session.import_id,
        "source": "history",
        "expected": 250,
    }
    assert actual[-1]["payload"] == {"import_id": session.import_id, "count": 250}
    assert [Message.model_validate(message).occurred_at for message in actual[1:-1]] == [
        item.occurred_at for item in historical
    ]
    assert runtime._store.pending_messages() == []


async def test_failed_middle_batch_blocks_later_data_and_restart_keeps_ids(
    runtime_factory: RuntimeFactory,
    backend: Any,
    clock: ManualClock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "batch-restart.db"
    first = runtime_factory(path)
    session = await first.emit_import("history", items(250, clock))
    original = first._client.post_events
    attempts: list[list[str]] = []

    async def fail_second(messages: Sequence[Message]) -> IngestResult:
        attempts.append([message.id for message in messages])
        if len(attempts) == 2:
            raise httpx.ReadError("lost connection")
        return await original(messages)

    monkeypatch.setattr(first._client, "post_events", fail_second)
    assert await first.deliver_outbox() == 100
    assert len(attempts) == 2
    assert [row[1] for row in first._store.pending_messages()] == [
        message.id for message in session.messages[100:]
    ]
    first.close()
    second = runtime_factory(path)
    assert await second.deliver_outbox() == 152
    assert [message["id"] for message in backend.accepted] == [m.id for m in session.messages]
    assert [len(batch) for batch in posted_batches(backend)] == [100, 100, 52]


async def test_lost_response_replays_the_exact_batch_before_later_messages(
    runtime: AppRuntime,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = await runtime.emit_import("history", items(101, clock))
    original = runtime._client.post_events
    attempts: list[list[str]] = []

    async def lose_first(messages: Sequence[Message]) -> IngestResult:
        attempts.append([message.id for message in messages])
        result = await original(messages)
        if len(attempts) == 1:
            raise httpx.ReadError("accepted remotely, response lost")
        return result

    monkeypatch.setattr(runtime._client, "post_events", lose_first)
    assert await runtime.deliver_outbox() == 0
    assert len(runtime._store.pending_messages()) == 103
    assert await runtime.deliver_outbox() == 103
    assert attempts[0] == attempts[1] == [m.id for m in session.messages[:100]]
    assert attempts[2] == [m.id for m in session.messages[100:]]


async def test_concurrent_flushes_cannot_overtake_a_failed_batch(
    runtime: AppRuntime,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = await runtime.emit_import("history", items(101, clock))
    original = runtime._client.post_events
    entered, release = asyncio.Event(), asyncio.Event()
    attempts: list[list[str]] = []

    async def hold_first(messages: Sequence[Message]) -> IngestResult:
        attempts.append([m.id for m in messages])
        if len(attempts) == 1:
            entered.set()
            await release.wait()
            raise httpx.ReadError("failed")
        return await original(messages)

    monkeypatch.setattr(runtime._client, "post_events", hold_first)
    first = asyncio.create_task(runtime.deliver_outbox())
    await asyncio.wait_for(entered.wait(), timeout=2)
    second = asyncio.create_task(runtime.deliver_outbox())
    await asyncio.sleep(0)
    assert len(attempts) == 1
    release.set()
    assert list(await asyncio.gather(first, second)) == [0, 103]
    assert attempts[0] == attempts[1] == [m.id for m in session.messages[:100]]
    assert attempts[2] == [m.id for m in session.messages[100:]]


async def test_delivery_snapshot_defers_events_appended_during_a_post(
    runtime: AppRuntime,
    backend: Any,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await runtime.emit_import("history", items(101, clock))
    original = runtime._client.post_events
    appended: list[Message] = []

    async def add_during_post(messages: Sequence[Message]) -> IngestResult:
        if not appended:
            appended.append(await runtime.emit("demo.thing_happened", {"name": "later", "kcal": 0}))
        return await original(messages)

    monkeypatch.setattr(runtime._client, "post_events", add_during_post)
    assert await runtime.deliver_outbox() == 103
    assert [row[1] for row in runtime._store.pending_messages()] == [appended[0].id]
    assert await runtime.deliver_outbox() == 1
    assert [len(batch) for batch in posted_batches(backend)] == [100, 3, 1]


async def test_cancellation_retains_the_batch_and_releases_the_delivery_lock(
    runtime: AppRuntime,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = await runtime.emit_import("history", items(1, clock))
    original = runtime._client.post_events
    entered = asyncio.Event()

    async def hang(messages: Sequence[Message]) -> IngestResult:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(runtime._client, "post_events", hang)
    task = asyncio.create_task(runtime.deliver_outbox())
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [row[1] for row in runtime._store.pending_messages()] == [m.id for m in session.messages]
    monkeypatch.setattr(runtime._client, "post_events", original)
    assert await asyncio.wait_for(runtime.deliver_outbox(), timeout=2) == 3


async def test_other_spaces_stay_queued_and_do_not_block_this_space(
    runtime: AppRuntime,
    backend: Any,
) -> None:
    message = await runtime.emit("demo.thing_happened", {"name": "own", "kcal": 1})
    foreign = message.model_copy(update={"space": "other", "id": runtime.new_id()})
    with runtime.transaction() as conn:
        runtime._store.enqueue_message(conn, foreign.id, foreign.space, foreign.model_dump_json())
    assert await runtime.deliver_outbox() == 1
    assert [m["id"] for m in backend.accepted] == [message.id]
    assert [row[1] for row in runtime._store.pending_messages()] == [foreign.id]


async def test_import_and_connector_cursor_roll_back_together(
    runtime: AppRuntime,
    clock: ManualClock,
) -> None:
    with runtime.transaction() as conn:
        conn.execute("CREATE TABLE demo_cursor (value INTEGER)")
        conn.execute("INSERT INTO demo_cursor VALUES (1)")

    def crash() -> None:
        with runtime.transaction() as conn:
            conn.execute("UPDATE demo_cursor SET value = 2")
            runtime.queue_import(conn, "history", items(2, clock))
            raise RuntimeError("crash before commit")

    with pytest.raises(RuntimeError, match="crash"):
        crash()
    assert runtime._store.pending_messages() == []
    with runtime.transaction() as conn:
        assert conn.execute("SELECT value FROM demo_cursor").fetchone()[0] == 1
        session = runtime.queue_import(conn, "history", items(2, clock))
        conn.execute("UPDATE demo_cursor SET value = 3")
    assert len(runtime._store.pending_messages()) == len(session.messages) == 4


async def test_caught_enqueue_error_does_not_leave_partial_import_markers(
    runtime: AppRuntime,
    clock: ManualClock,
) -> None:
    with runtime.transaction() as conn:
        conn.execute("CREATE TABLE demo_cursor (value INTEGER)")
        conn.execute("""CREATE TRIGGER reject_finish BEFORE INSERT ON outbox
            WHEN NEW.payload LIKE '%"type":"import.finished"%'
            BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="simulated disk failure"):
            runtime.queue_import(conn, "history", items(1, clock))
        conn.execute("INSERT INTO demo_cursor VALUES (7)")
    assert runtime._store.pending_messages() == []
    with runtime.transaction() as conn:
        assert conn.execute("SELECT value FROM demo_cursor").fetchone()[0] == 7


@pytest.mark.parametrize("bad", ["payload", "marker", "time", "source"])
async def test_invalid_import_never_queues_a_partial_session(
    runtime: AppRuntime,
    clock: ManualClock,
    bad: str,
) -> None:
    batch = items(2, clock)
    source = "history"
    if bad == "payload":
        batch.append(ImportItem(type="demo.thing_happened", payload={}, occurred_at=clock.now()))
    elif bad == "marker":
        batch.append(ImportItem(type="import.finished", payload={}, occurred_at=clock.now()))
    elif bad == "time":
        batch.append(
            ImportItem(type="import.item", payload={}, occurred_at=clock.now().replace(tzinfo=None))
        )
    else:
        source = ""
    with pytest.raises((ValueError, ValidationError, jsonschema.ValidationError)):
        await runtime.emit_import(source, batch)
    assert runtime._store.pending_messages() == []


async def test_import_resources_and_empty_sessions_follow_the_contract(
    runtime: AppRuntime,
    clock: ManualClock,
) -> None:
    resource = ResourceRef(uri="demo://blob/1", mime_type="text/plain")
    session = await runtime.emit_import(
        "files",
        [
            ImportItem(
                type="import.item",
                payload={"text": "note"},
                occurred_at=clock.now() - timedelta(days=5),
                resources=(resource,),
                causation_id=runtime.new_id(),
            )
        ],
        import_id="files-session",
    )
    assert session.messages[1].resources == [resource]
    assert session.messages[1].causation_id is not None
    assert {m.correlation_id for m in session.messages} == {"files-session"}
    empty = await runtime.emit_import("empty", [])
    assert [m.type for m in empty.messages] == ["import.started", "import.finished"]
    assert empty.messages[0].payload["expected"] == empty.messages[1].payload["count"] == 0


async def test_batch_acknowledgement_rolls_back_if_sqlite_delete_fails(tmp_path: Path) -> None:
    store = Store(tmp_path / "ack.db")
    try:
        with store.transaction() as conn:
            for index in range(3):
                store.enqueue_message(conn, str(index), "s", "{}")
            conn.execute("""CREATE TRIGGER reject_delete BEFORE DELETE ON outbox
                WHEN OLD.message_id = '1'
                BEGIN SELECT RAISE(ABORT, 'ack interrupted'); END""")
        before = store.pending_messages()
        with pytest.raises(sqlite3.IntegrityError, match="ack interrupted"):
            store.delete_messages(row[0] for row in before)
        assert store.pending_messages() == before
    finally:
        store.close()


async def test_events_and_command_outcomes_share_one_ordered_batch(
    runtime: AppRuntime,
    backend: Any,
    command: Callable[..., Message],
) -> None:
    @runtime.tool("demo.query_thing")
    async def query(call: ToolCall) -> dict[str, Any]:
        return {"found": True}

    first = await runtime.emit("demo.thing_happened", {"name": "before", "kcal": 1})
    query_command = command("demo.query_thing", args={})
    await runtime._handle_command(query_command)
    last = await runtime.emit("demo.thing_happened", {"name": "after", "kcal": 2})
    assert await runtime.deliver_outbox() == 3
    (batch,) = posted_batches(backend)
    assert [message["type"] for message in batch] == [
        "demo.thing_happened",
        "command.outcome",
        "demo.thing_happened",
    ]
    assert batch[0]["id"] == first.id
    assert batch[1]["causation_id"] == query_command.id
    assert batch[1]["payload"]["status"] == "executed"
    assert batch[-1]["id"] == last.id
