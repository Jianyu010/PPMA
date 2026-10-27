"""History import, live changes, echo suppression and at-most-once commands, on a fake PPMA.

Everything runs on the App SDK (``ppma_bridge.sdk``); this connector only adds the sensing and the
confirmation dialogs. The fake PPMA is an ``httpx.MockTransport`` and the store is ``FakeStore``.
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sdk.dialogs import NoAnswer

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_eventkit.connector import Connector
from ppma_eventkit.store import CalendarInfo, Event, FakeStore, Reminder

from .conftest import FakeAsker, FakePpma

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)


def _link(store: FakeStore, data_dir: Path, ppma: FakePpma, **kwargs: Any) -> Connector:
    link = Connector(
        store,
        data_dir,
        "http://127.0.0.1:8790",
        clock=lambda: NOW,
        poll_seconds=3600.0,
        **kwargs,
    )
    link.runtime.replace_client(ppma.client())
    return link


def dentist(**changes: Any) -> Event:
    fields: dict[str, Any] = {
        "id": "u1",
        "title": "Dentist",
        "start": NOW + H,
        "end": NOW + 2 * H,
        "all_day": False,
        "calendar": "Home",
        "created_at": NOW - 10 * 24 * H,
    }
    return Event(**{**fields, **changes})


def _standard(type_: str, payload: dict[str, Any], *, confidence: float = 1.0) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0.0.0"),
        target="eventkit",
        occurred_at=NOW,
        payload=payload,
        confidence=confidence,
        rationale="test",
        decision_id=new_ulid(),
        expires_at=NOW + H,
    )


async def _wait_for(check: Callable[[], bool]) -> None:
    for _ in range(300):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never became true")


@pytest.mark.anyio
async def test_first_link_imports_history_as_one_session(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()], reminders=[Reminder("r1", "Call mum", "Home")])
    count = await _link(store, tmp_path, ppma).sync()
    assert count == 2
    assert ppma.types() == [
        "import.started",
        "eventkit.event_added",
        "eventkit.reminder_added",
        "import.finished",
    ]
    session = ppma.posted[0]["payload"]["import_id"]
    assert {m["correlation_id"] for m in ppma.posted} == {session}
    assert ppma.posted[0]["payload"]["source"] == "calendar and reminders history"
    assert ppma.posted[0]["payload"]["expected"] == 2
    assert ppma.posted[-1]["payload"] == {"import_id": session, "count": 2}
    assert ppma.batch_sizes == [4]  # the SDK delivers the whole session in one POST
    assert ppma.posted[1]["occurred_at"].startswith("2026-10-09")  # creation time, not now


@pytest.mark.anyio
async def test_a_long_history_is_delivered_whole(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist(id=f"u{n}") for n in range(250)])
    assert await _link(store, tmp_path, ppma).sync() == 250
    assert len(ppma.posted) == 252
    assert sum(m["type"] == "eventkit.event_added" for m in ppma.posted) == 250


@pytest.mark.anyio
async def test_after_history_only_changes_are_posted(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    await link.sync()
    ppma.posted.clear()
    assert await link.sync() == 0
    store.event_items["u1"] = dentist(start=NOW + 3 * H, end=NOW + 4 * H)
    await link.sync()
    assert ppma.types() == ["eventkit.event_changed"]
    assert ppma.posted[0].get("correlation_id") is None


@pytest.mark.anyio
async def test_a_restart_does_not_report_everything_again(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    first = _link(store, tmp_path, ppma)
    await first.sync()
    first.close()
    ppma.posted.clear()
    second = _link(store, tmp_path, ppma)
    assert await second.sync() == 0
    second.close()


@pytest.mark.anyio
async def test_ppmas_own_block_is_not_news_but_a_user_edit_names_its_command(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    await link.sync()
    add = command(
        "add_block",
        {"title": "Run", "start": (NOW + H).isoformat(), "end": (NOW + 2 * H).isoformat()},
    )
    await link.runtime._handle_command(add)
    await link.runtime.deliver_outbox()
    outcome = ppma.posted[-1]
    assert outcome["type"] == "command.outcome"
    assert outcome["causation_id"] == add.id
    assert outcome["payload"]["status"] == "executed"
    ppma.posted.clear()

    assert await link.sync() == 0  # the block PPMA made is not reported back
    item_id = next(iter(store.event_items))
    store.event_items[item_id] = replace(
        store.event_items[item_id], start=NOW + 2 * H, end=NOW + 3 * H
    )
    await link.sync()
    assert [(m["type"], m["causation_id"]) for m in ppma.posted] == [
        ("eventkit.event_changed", add.id)
    ]


@pytest.mark.anyio
async def test_a_redelivered_command_runs_once_with_the_same_outcome(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    add = command("add_reminder", {"title": "Stretch", "due": (NOW + H).isoformat()})
    await link.runtime._handle_command(add)
    await link.runtime.deliver_outbox()
    await link.runtime._handle_command(add)  # after a restart too
    await link.runtime.deliver_outbox()
    assert len(store.reminder_items) == 1
    assert len(ppma.posted) == 2
    assert ppma.posted[0] == ppma.posted[1]


@pytest.mark.anyio
async def test_writes_outside_the_ppma_space_are_refused_not_failed(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore(events=[dentist()])  # the user's own event, not PPMA's
    link = _link(store, tmp_path, ppma)
    try:
        moved = command(
            "move_block",
            {"id": "u1", "start": (NOW + 3 * H).isoformat(), "end": (NOW + 4 * H).isoformat()},
        )
        await link.runtime._handle_command(moved)
        missing = command("remove_reminder", {"id": "nope"})
        await link.runtime._handle_command(missing)
        await link.runtime.deliver_outbox()
        outcomes = [m for m in ppma.posted if m["type"] == "command.outcome"]
        assert [m["causation_id"] for m in outcomes] == [moved.id, missing.id]
        assert [m["payload"]["status"] for m in outcomes] == ["rejected", "rejected"]
        assert "PPMA" in str(outcomes[0]["payload"]["detail"])
        assert "no longer exists" in str(outcomes[1]["payload"]["detail"])
        assert store.event_items["u1"].start == NOW + H  # untouched by both refusals
    finally:
        link.close()


@pytest.mark.anyio
async def test_the_stream_resumes_from_the_saved_cursor(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    add = command("add_reminder", {"title": "Stretch"})
    ppma.stream_body = f"id: 42\ndata: {add.model_dump_json()}\n\n".encode()
    task = asyncio.create_task(link.runtime.run())
    try:
        await _wait_for(lambda: bool(ppma.posted))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert link.runtime._store.get_last_event_id("me") == "42"
    assert len(store.reminder_items) == 1

    client = link.runtime._client
    async for _frame in client.stream_frames(last_event_id="42"):
        pass
    assert ppma.stream_headers[-1]["last-event-id"] == "42"


@pytest.mark.anyio
async def test_a_failed_post_is_retried_with_the_same_ids(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    ppma.fail_posts = 10
    await link.sync()
    assert ppma.posted == []
    tried = list(ppma.attempted)
    assert len(tried) == 3
    link.close()

    ppma.fail_posts = 0
    restart = _link(store, tmp_path, ppma)  # a restart: only the SDK store carries over
    await restart.sync()
    assert [m["id"] for m in ppma.posted] == tried  # same import, same ids: PPMA dedupes
    assert ppma.types().count("import.started") == 1

    ppma.posted.clear()
    store.event_items["u1"] = dentist(title="Dentist (moved)")
    ppma.fail_posts = 1
    await restart.sync()
    await restart.sync()
    assert ppma.types() == ["eventkit.event_changed"]  # reported once, not twice
    restart.close()


@pytest.mark.anyio
async def test_an_unreadable_frame_is_skipped_and_the_stream_moves_on(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    first = command("add_reminder", {"title": "Stretch"})
    second = command("add_reminder", {"title": "Stretch again"})
    ppma.stream_body = (
        f"id: 1\ndata: {{not json\n\n"
        f"id: 2\ndata: {first.model_dump_json()}\n\n"
        f"id: 3\ndata: {second.model_dump_json()}\n\n"
    ).encode()
    task = asyncio.create_task(link.runtime.run())
    try:
        await _wait_for(lambda: len(store.reminder_items) == 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(store.reminder_items) == 2
    assert link.runtime._store.get_last_event_id("me") == "3"


@pytest.mark.anyio
async def test_messages_for_other_apps_or_events_are_ignored(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    foreign = command("add_reminder", {"title": "x"}).model_copy(update={"target": "mail"})
    event = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="eventkit.event_added",
        space="me",
        source=Source(app="eventkit", app_version="0.0.0"),
        occurred_at=NOW,
        payload={},
    )
    ppma.stream_body = (
        f"id: 1\ndata: {foreign.model_dump_json()}\n\nid: 2\ndata: {event.model_dump_json()}\n\n"
    ).encode()
    seen = [frame.message.type async for frame in link.runtime._client.stream_frames()]
    assert seen == ["eventkit.event_added"]  # the foreign command never reaches the runtime
    await link.runtime._handle_command(event)
    assert ppma.posted == []
    assert store.reminder_items == {}


async def _link_with_block(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message], **kwargs: Any
) -> tuple[Connector, FakeStore, str]:
    store = FakeStore()
    link = _link(store, tmp_path, ppma, **kwargs)
    await link.sync()
    add = command(
        "add_block",
        {"title": "Run", "start": (NOW + H).isoformat(), "end": (NOW + 2 * H).isoformat()},
        confidence=0.9,
    )
    await link.runtime._handle_command(add)
    await link.runtime.deliver_outbox()
    ppma.posted.clear()
    return link, store, next(iter(store.event_items))


@pytest.mark.anyio
async def test_a_below_threshold_delete_asked_and_allowed(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    asker = FakeAsker(["Allow"])
    link, store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5)
    await link.runtime._handle_command(remove)
    assert [c.command_id for c in link.runtime.pending_confirmations()] == [remove.id]

    await link.confirm_pending()
    await link.runtime.deliver_outbox()
    assert item_id not in store.event_items
    assert ppma.posted[-1]["payload"]["status"] == "executed"
    assert ppma.posted[-1]["payload"]["path"] == "asked"


@pytest.mark.anyio
async def test_a_below_threshold_delete_declined_is_rejected(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    asker = FakeAsker(["Don't allow"])
    link, store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5)
    await link.runtime._handle_command(remove)

    await link.confirm_pending()
    await link.runtime.deliver_outbox()
    assert item_id in store.event_items
    assert ppma.posted[-1]["payload"]["status"] == "rejected"


@pytest.mark.anyio
async def test_a_below_threshold_delete_with_no_answer_stays_asked(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    asker = FakeAsker([None])
    link, store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5)
    await link.runtime._handle_command(remove)

    await link.confirm_pending()
    assert [c.command_id for c in link.runtime.pending_confirmations()] == [remove.id]
    assert item_id in store.event_items
    assert all(m["type"] != "command.outcome" for m in ppma.posted)


@pytest.mark.anyio
async def test_a_confirmation_nobody_answered_is_shown_again(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    # A dialog waits at most an hour; a command due later must be shown again, not forgotten.
    asker = FakeAsker([NoAnswer("timed out"), "Allow"])
    link, store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5, expires_in=24 * H)
    await link.runtime._handle_command(remove)

    await link.confirm_pending()
    assert [c.command_id for c in link.runtime.pending_confirmations()] == [remove.id]
    await link.confirm_pending()
    await link.runtime.deliver_outbox()
    assert len(asker.asked) == 2
    assert item_id not in store.event_items
    assert ppma.posted[-1]["payload"]["status"] == "executed"


@pytest.mark.anyio
async def test_a_closed_confirmation_is_asked_again(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    asker = FakeAsker([None, "Don't allow"])
    link, _store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5, expires_in=24 * H)
    await link.runtime._handle_command(remove)

    await link.confirm_pending()  # closed without a choice: not a refusal
    assert [c.command_id for c in link.runtime.pending_confirmations()] == [remove.id]
    await link.confirm_pending()
    await link.runtime.deliver_outbox()
    assert len(asker.asked) == 2
    assert ppma.posted[-1]["payload"]["status"] == "rejected"
    await link.confirm_pending()
    assert link.confirmer.shown == set()  # answered ids are forgotten on the next pass


@pytest.mark.anyio
async def test_a_confirmation_that_expired_while_shown_does_not_stop_the_loop(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    asker = FakeAsker(["Allow"])
    link, store, item_id = await _link_with_block(ppma, tmp_path, command, asker=asker)
    remove = command("remove_block", {"id": item_id}, confidence=0.5)
    await link.runtime._handle_command(remove)

    async def expire_first(*args: Any, **kwargs: Any) -> None:
        raise KeyError(remove.id)  # what the SDK raises for a command no longer asked

    link.runtime.confirm = expire_first  # type: ignore[method-assign]
    await link.confirm_pending()  # logged, not raised
    assert item_id in store.event_items


@pytest.mark.anyio
async def test_a_command_during_a_poll_is_not_reported_back_as_news(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    await link.sync()
    ppma.posted.clear()
    add = command(
        "add_block",
        {"title": "Run", "start": (NOW + H).isoformat(), "end": (NOW + 2 * H).isoformat()},
    )
    read = link._read

    async def read_then_command() -> Any:
        snapshot = await read()  # the poll read the store before the command's block existed
        await link.runtime._handle_command(add)
        return snapshot

    link._read = read_then_command  # type: ignore[method-assign]
    assert await link.sync() == 0
    link._read = read  # type: ignore[method-assign]
    await link.runtime.deliver_outbox()
    assert [m["type"] for m in ppma.posted] == ["command.outcome"]
    ppma.posted.clear()

    assert await link.sync() == 0  # PPMA's own block is still not news
    assert ppma.posted == []


@pytest.mark.anyio
async def test_ui_notify_reaches_the_asker(ppma: FakePpma, tmp_path: Path) -> None:
    asker = FakeAsker()
    link = _link(FakeStore(), tmp_path, ppma, asker=asker)
    await link.sync()
    note = _standard("ui.notify", {"title": "Hi", "body": "there", "severity": "warning"})
    await link.runtime._handle_command(note)
    await link.runtime.deliver_outbox()
    assert asker.notifications == [("Hi", "there", "attention")]
    assert asker.refs == [note.id]  # one notification per command with the feed's copy (#738)
    assert ppma.posted[-1]["payload"]["status"] == "executed"


@pytest.mark.anyio
async def test_another_install_reimports_history(ppma: FakePpma, tmp_path: Path) -> None:
    from ppma_eventkit.local_state import load_state

    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    try:
        link.runtime.prepare_install("http://127.0.0.1:8765")  # the first link: no reset
        await link.sync()
        assert ppma.types().count("import.started") == 1
        assert link.state.imported is True
        # What NativePairing.connect runs on a move to another install (#554): the SDK
        # transaction resets the connector's sensing state through its hook.
        assert link.runtime.prepare_install("http://127.0.0.1:9999") is True
        with link.runtime.transaction() as conn:
            assert load_state(conn).imported is False  # the database has the reset
        assert link.state.imported is True  # memory adopts it at the next poll (#630)
        await link.sync()
        assert ppma.types().count("import.started") == 2
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_relink_during_a_poll_still_reimports(ppma: FakePpma, tmp_path: Path) -> None:
    from ppma_eventkit.local_state import load_state

    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    try:
        link.runtime.prepare_install("http://127.0.0.1:8765")  # the first link: no reset
        await link.sync()
        assert link.state.imported is True
        ppma.posted.clear()
        read = link._read

        async def read_then_relink() -> Any:
            snapshot = await read()  # the poll read the store before the relink reset it
            # The owner unlinks and relinks to another PPMA while the poll is mid-read; the
            # old _reimport ran under the poll lock, the hook does not (#630).
            assert link.runtime.prepare_install("http://127.0.0.1:9999") is True
            return snapshot

        link._read = read_then_relink  # type: ignore[method-assign]
        assert await link.sync() == 0  # its snapshot predates the reset: discarded
        link._read = read  # type: ignore[method-assign]
        # The reset stands in the database; the discarded poll never wrote imported=True to
        # memory, which follows the store at the next poll (#630).
        with link.runtime.transaction() as conn:
            assert load_state(conn).imported is False
        assert link.state.imported is True
        await link.sync()
        assert ppma.types().count("import.started") == 1  # history again for the new install
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_failed_reset_write_leaves_memory_as_the_database(
    ppma: FakePpma, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma_eventkit.local_state import load_state, save_state

    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    try:
        link.runtime.prepare_install("http://127.0.0.1:8765")
        await link.sync()
        assert link.state.imported is True

        def failing(conn: Any, state: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("ppma_eventkit.connector.save_state", failing)
        with pytest.raises(OSError, match="disk full"):
            link.runtime.prepare_install("http://127.0.0.1:9999")  # the switch rolls back
        monkeypatch.setattr("ppma_eventkit.connector.save_state", save_state)
        assert link.state.imported is True  # memory never saw the reset
        assert set(link.state.snapshot.events) == {"u1"}
        with link.runtime.transaction() as conn:
            assert load_state(conn).imported is True  # neither did the database
        assert link.runtime.prepare_install("http://127.0.0.1:9999") is True  # a retry switches
        with link.runtime.transaction() as conn:
            assert load_state(conn).imported is False  # the database resets; memory follows
    finally:
        link.close()


class _FailingSwitch:
    """Wrap the store's connection so the SDK's own install write fails after the hook.

    The install-switch transaction runs the connector's reset hook and only then writes the
    ``linked_install`` row (#630): failing that write rolls the hook's reset back with the
    whole switch, which is exactly the case the hook must not have reached memory for.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> Any:
        if (
            sql.startswith("INSERT INTO kv")
            and params
            and str(params[0]).startswith("linked_install:")
        ):
            raise OSError("disk full")
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


@pytest.mark.anyio
async def test_a_rolled_back_install_switch_resets_neither_memory_nor_the_next_poll(
    ppma: FakePpma, tmp_path: Path
) -> None:
    from ppma_eventkit.local_state import load_state

    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    try:
        link.runtime.prepare_install("http://127.0.0.1:8765")
        await link.sync()
        assert link.state.imported is True
        ppma.posted.clear()

        conn = link.runtime._store._conn
        link.runtime._store._conn = _FailingSwitch(conn)  # type: ignore[assignment]  # a stand-in whose one write fails
        try:
            with pytest.raises(OSError, match="disk full"):
                link.runtime.prepare_install("http://127.0.0.1:9999")  # rolls back
        finally:
            link.runtime._store._conn = conn

        assert link.state.imported is True  # memory never saw the reset
        assert set(link.state.snapshot.events) == {"u1"}
        assert link.runtime._store.get_value("linked_install:me") == "http://127.0.0.1:8765"
        with link.runtime.transaction() as conn2:
            assert load_state(conn2).imported is True  # neither did the database
        assert await link.sync() == 0  # the next poll diffs; it does not re-import history
        assert ppma.posted == []
    finally:
        link.close()


OLD_COMMAND = "01JCCCCCCCCCCCCCCCCCCCCCCC"


def _legacy_state() -> dict[str, Any]:
    return {
        "events": [
            {
                "id": "p1",
                "title": "Focus",
                "start": (NOW + H).isoformat(),
                "end": (NOW + 2 * H).isoformat(),
                "all_day": False,
                "calendar": "PPMA",
                "location": None,
                "ppma": True,
                "created_at": NOW.isoformat(),
            }
        ],
        "reminders": [
            {
                "id": "r1",
                "title": "Call mum",
                "list": "Home",
                "list_id": "home",
                "due": None,
                "completed": False,
                "completed_at": None,
                "ppma": False,
                "created_at": None,
            }
        ],
        "created_by": {"p1": "CMD"},
        "imported": True,
        "linked_to": "http://127.0.0.1:8765",
        "cursor": "9",
        "outbox": [
            {
                "id": "01JAAAAAAAAAAAAAAAAAAAAAAA",
                "kind": "event",
                "type": "eventkit.reminder_added",
                "space": "me",
                "source": {"app": "eventkit", "app_version": "0.1.0"},
                "occurred_at": NOW.isoformat(),
                "payload": {
                    "id": "r1",
                    "title": "Call mum",
                    "list": "Home",
                    "due": None,
                    "completed": False,
                    "ppma": False,
                },
            },
            {"id": "x"},
        ],
        "outcomes": {
            "CMD": {"id": "y"},
            OLD_COMMAND: {
                "id": "01JBBBBBBBBBBBBBBBBBBBBBBB",
                "kind": "event",
                "type": "command.outcome",
                "space": "me",
                "source": {"app": "eventkit", "app_version": "0.1.0"},
                "occurred_at": NOW.isoformat(),
                "causation_id": OLD_COMMAND,
                "payload": {"status": "executed", "path": "auto", "result": {"id": "p1"}},
            },
        },
    }


def test_a_previous_install_state_json_is_migrated(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text(json.dumps(_legacy_state()), encoding="utf-8")
    link = Connector(FakeStore(), tmp_path, "http://127.0.0.1:8790", clock=lambda: NOW)
    try:
        assert (tmp_path / "state.json.migrated").exists()
        assert not (tmp_path / "state.json").exists()
        assert link.state.imported is True
        assert link.state.created_by == {"p1": "CMD"}
        assert set(link.state.snapshot.events) == {"p1"}
        assert set(link.state.snapshot.reminders) == {"r1"}
        # The unsent message keeps its id (PPMA dedupes); the unreadable one is dropped.
        pending = link.runtime._store.pending_messages()
        assert [row[1] for row in pending] == ["01JAAAAAAAAAAAAAAAAAAAAAAA"]
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_command_the_previous_install_ran_is_not_run_again(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    (tmp_path / "state.json").write_text(json.dumps(_legacy_state()), encoding="utf-8")
    store = FakeStore()
    link = _link(store, tmp_path, ppma)
    try:
        again = command(
            "add_block",
            {"title": "Run", "start": (NOW + H).isoformat(), "end": (NOW + 2 * H).isoformat()},
        ).model_copy(update={"id": OLD_COMMAND})
        await link.runtime._handle_command(again)  # PPMA redelivers it on the fresh stream
        await link.runtime.deliver_outbox()
        assert store.event_items == {}  # not executed a second time
        outcomes = [m for m in ppma.posted if m["type"] == "command.outcome"]
        assert [m["id"] for m in outcomes] == ["01JBBBBBBBBBBBBBBBBBBBBBBB"]  # the saved one
    finally:
        link.close()


def test_a_store_error_while_recording_handled_commands_keeps_state_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F1 on #1732: a failed write aborts the migration, so the next start redoes it."""
    import sqlite3

    from ppma_bridge.sdk import AppRuntime

    def broken(self: AppRuntime, conn: sqlite3.Connection, outcome: Message) -> bool:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(AppRuntime, "record_handled", broken)
    (tmp_path / "state.json").write_text(json.dumps(_legacy_state()), encoding="utf-8")
    with pytest.raises(sqlite3.OperationalError):
        Connector(FakeStore(), tmp_path, "http://127.0.0.1:8790", clock=lambda: NOW)
    assert (tmp_path / "state.json").exists()
    assert not (tmp_path / "state.json.migrated").exists()


def test_state_json_is_renamed_only_after_its_rows_are_saved(tmp_path: Path) -> None:
    import sqlite3

    from ppma_eventkit import local_state

    (tmp_path / "state.json").write_text(json.dumps(_legacy_state()), encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    legacy = local_state.migrate(tmp_path, conn)
    assert legacy is not None
    assert (tmp_path / "state.json").exists()  # a crash before the commit migrates it again
    local_state.finish_migration(tmp_path)
    assert not (tmp_path / "state.json").exists()
    assert (tmp_path / "state.json.migrated").exists()


def test_a_previous_install_connection_json_is_renamed(tmp_path: Path) -> None:
    (tmp_path / "connection.json").write_text(
        json.dumps({"ppma_url": "http://127.0.0.1:8765", "space": "me", "token": "t"}),
        encoding="utf-8",
    )
    link = Connector(FakeStore(), tmp_path, "http://127.0.0.1:8790", clock=lambda: NOW)
    try:
        assert (tmp_path / "ppma-connection.json").exists()
        assert not (tmp_path / "connection.json").exists()
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_failed_reset_adoption_is_retried_by_the_next_poll(
    ppma: FakePpma, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#630 review F4: the pending reset is cleared only once its re-read succeeded."""
    from ppma_eventkit import connector as connector_module
    from ppma_eventkit.local_state import load_state

    store = FakeStore(events=[dentist()])
    link = _link(store, tmp_path, ppma)
    try:
        link.runtime.prepare_install("http://127.0.0.1:8765")
        await link.sync()
        assert link.runtime.prepare_install("http://127.0.0.1:9999") is True

        def broken(conn: Any) -> Any:
            raise OSError("disk I/O error")

        monkeypatch.setattr(connector_module, "load_state", broken)
        with pytest.raises(OSError, match="disk I/O"):
            await link.sync()
        monkeypatch.setattr(connector_module, "load_state", load_state)
        await link.sync()
        assert ppma.types().count("import.started") == 2  # history again for the new install
    finally:
        link.close()


# ---------------------------------------------------------------- write scope (ADR-0037 A2)


def _move(command: Callable[..., Message], item_id: str) -> Message:
    return command(
        "move_block",
        {"id": item_id, "start": (NOW + 3 * H).isoformat(), "end": (NOW + 4 * H).isoformat()},
    )


async def _outcome(link: Connector, ppma: FakePpma, message: Message) -> dict[str, Any]:
    await link.runtime._handle_command(message)
    await link.runtime.deliver_outbox()
    (outcome,) = [
        m for m in ppma.posted if m["type"] == "command.outcome" and m["causation_id"] == message.id
    ]
    payload: dict[str, Any] = outcome["payload"]
    return payload


@pytest.mark.anyio
async def test_a_calendar_the_owner_switched_on_can_be_changed_and_others_cannot(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore(events=[dentist(calendar_id="cal-1"), dentist(id="u2", calendar_id="cal-2")])
    store.calendar_infos = [
        CalendarInfo("cal-1", "Xiaohuolong008", "Gmail"),
        CalendarInfo("cal-2", "LZ_Meetings", "Gmail"),
    ]
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.refresh_scope()
        assert [(t["id"], t["group"]) for t in ppma.reported_targets] == [
            ("cal-1", "Gmail"),
            ("cal-2", "Gmail"),
        ]
        # Everything is off until the owner switches a calendar on.
        assert (await _outcome(link, ppma, _move(command, "u1")))["status"] == "rejected"
        ppma.switched_on = {"cal-1"}
        await link.refresh_scope()
        assert store.event("u1") is not None
        assert store.event("u1").writable  # type: ignore[union-attr]
        assert not store.event("u2").writable  # type: ignore[union-attr]
        assert (await _outcome(link, ppma, _move(command, "u1")))["status"] == "executed"
        assert store.event_items["u1"].start == NOW + 3 * H
        refused = await _outcome(link, ppma, _move(command, "u2"))
        assert refused["status"] == "rejected"
        assert "allowed" in str(refused["detail"])
        ppma.switched_on = set()  # switched off again
        await link.refresh_scope()
        assert not store.event("u1").writable  # type: ignore[union-attr]
    finally:
        link.close()


@pytest.mark.anyio
async def test_switches_close_when_ppma_cannot_be_read_for_a_while(
    ppma: FakePpma, tmp_path: Path
) -> None:
    now = [NOW]
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    link = Connector(
        store, tmp_path, "http://127.0.0.1:8790", clock=lambda: now[0], poll_seconds=3600.0
    )
    link.runtime.replace_client(ppma.client())
    link.pairing.client = ppma.client()
    try:
        ppma.switched_on = {"cal-1"}
        await link.refresh_scope()
        assert store.event("u1").writable  # type: ignore[union-attr]
        ppma.scope_down = True
        now[0] = NOW + timedelta(seconds=30)
        await link.refresh_scope()
        assert store.event("u1").writable  # type: ignore[union-attr]  # briefly kept
        now[0] = NOW + timedelta(minutes=10)
        await link.refresh_scope()
        assert not store.event("u1").writable  # type: ignore[union-attr]
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_flip_corrects_soon_events_only_and_once(ppma: FakePpma, tmp_path: Path) -> None:
    soon = dentist(calendar_id="cal-1")
    later = dentist(id="u2", calendar_id="cal-1", start=NOW + 30 * 24 * H, end=NOW + 31 * 24 * H)
    past = dentist(id="u3", calendar_id="cal-1", start=NOW - 5 * 24 * H, end=NOW - 5 * 24 * H + H)
    store = FakeStore(events=[soon, later, past])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.refresh_scope()
        await link.sync()
        ppma.switched_on = {"cal-1"}
        await link.refresh_scope()
        assert await link.sync() == 1  # only the event starting soon: not later, not past
        assert ppma.posted[-1]["payload"]["writable"] is True
        assert await link.sync() == 0
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_new_install_hears_the_calendars_again(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore()
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.refresh_scope()
        ppma.reported_targets = []  # another install: it holds none of them
        await link.refresh_scope()
        assert [t["id"] for t in ppma.reported_targets] == ["cal-1"]
    finally:
        link.close()


@pytest.mark.anyio
async def test_an_over_long_calendar_name_is_cut_not_fatal(ppma: FakePpma, tmp_path: Path) -> None:
    store = FakeStore()
    store.calendar_infos = [CalendarInfo("cal-1", "N" * 500, "A" * 500)]
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.refresh_scope()
        assert len(ppma.reported_targets[0]["title"]) == 200
        assert len(ppma.reported_targets[0]["group"]) == 200
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_move_to_another_install_closes_every_calendar(
    ppma: FakePpma, tmp_path: Path
) -> None:
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        ppma.switched_on = {"cal-1"}
        await link.refresh_scope()
        assert store.event("u1").writable  # type: ignore[union-attr]
        with link.runtime.transaction() as conn:
            link._reset_sensing(conn)
        assert not store.event("u1").writable  # type: ignore[union-attr]
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_reopen_after_a_fail_closed_close_corrects_writable(
    ppma: FakePpma, tmp_path: Path
) -> None:
    now = [NOW]
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    link = Connector(
        store, tmp_path, "http://127.0.0.1:8790", clock=lambda: now[0], poll_seconds=3600.0
    )
    link.runtime.replace_client(ppma.client())
    link.pairing.client = ppma.client()
    try:
        ppma.switched_on = {"cal-1"}
        await link.refresh_scope()
        await link.sync()  # history: writable true, calendar_id reported
        assert "calendar_id" in json.dumps(ppma.posted)
        ppma.scope_down = True
        now[0] = NOW + timedelta(minutes=10)
        await link.refresh_scope()  # fail closed
        assert await link.sync() == 1  # PPMA hears it is no longer writable
        ppma.scope_down = False
        await link.refresh_scope()
        assert await link.sync() == 1  # and hears it is writable again
        assert ppma.posted[-1]["payload"]["writable"] is True
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_snapshot_saved_without_calendar_ids_is_not_news(
    ppma: FakePpma, tmp_path: Path
) -> None:
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    link = _link(store, tmp_path, ppma)
    try:
        await link.sync()
        # What a restart or an upgrade loads: the snapshot keeps no calendar_id.
        link.state.snapshot.events = {
            k: replace(e, calendar_id="") for k, e in link.state.snapshot.events.items()
        }
        assert await link.sync() == 0
    finally:
        link.close()


@pytest.mark.anyio
async def test_the_first_switch_read_after_a_restart_is_not_a_flip(
    ppma: FakePpma, tmp_path: Path
) -> None:
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    ppma.switched_on = {"cal-1"}
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.refresh_scope()
        await link.sync()
    finally:
        link.close()
    again = _link(store, tmp_path, ppma)  # a restart: the snapshot is loaded from disk
    again.pairing.client = ppma.client()
    try:
        await again.refresh_scope()
        assert await again.sync() == 0
    finally:
        again.close()


@pytest.mark.anyio
async def test_a_poll_that_ran_before_the_first_read_is_corrected_by_it(
    ppma: FakePpma, tmp_path: Path
) -> None:
    store = FakeStore(events=[dentist(calendar_id="cal-1")])
    store.calendar_infos = [CalendarInfo("cal-1", "Xiaohuolong008", "Gmail")]
    ppma.switched_on = {"cal-1"}
    link = _link(store, tmp_path, ppma)
    link.pairing.client = ppma.client()
    try:
        await link.sync()  # before any read: everything reported closed
        await link.refresh_scope()
        assert await link.sync() == 1
    finally:
        link.close()


# ---------------------------------------------------------------- reconcile (#630)


class _Interrupted(FakeStore):
    """A store whose next write of ``method`` is cut off, before or after it lands."""

    method: str | None = None
    landed = True
    error: BaseException = RuntimeError("EventKit stopped answering")

    def _cut[T](self, name: str, write: Callable[[], T]) -> T:
        if self.method != name:
            return write()
        self.method = None
        if self.landed:
            write()
        raise self.error

    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        return self._cut(
            "move_event", lambda: super(_Interrupted, self).move_event(item_id, start, end)
        )

    def remove_event(self, item_id: str) -> None:
        self._cut("remove_event", lambda: super(_Interrupted, self).remove_event(item_id))

    def complete_reminder(self, item_id: str) -> Reminder:
        return self._cut(
            "complete_reminder", lambda: super(_Interrupted, self).complete_reminder(item_id)
        )

    def remove_reminder(self, item_id: str) -> None:
        self._cut("remove_reminder", lambda: super(_Interrupted, self).remove_reminder(item_id))


_WRITES: dict[str, tuple[str, dict[str, Any]]] = {
    "move_block": (
        "move_event",
        {"id": "p1", "start": (NOW + 3 * H).isoformat(), "end": (NOW + 4 * H).isoformat()},
    ),
    "remove_block": ("remove_event", {"id": "p1"}),
    "complete_reminder": ("complete_reminder", {"id": "r1"}),
    "remove_reminder": ("remove_reminder", {"id": "r1"}),
}


def _ppma_items() -> _Interrupted:
    return _Interrupted(
        events=[dentist(id="p1", title="Focus", calendar="PPMA", ppma=True)],
        reminders=[Reminder("r1", "Stretch", "PPMA", ppma=True)],
        clock=lambda: NOW,
    )


def _landed(store: FakeStore, tool: str) -> bool:
    """Whether ``tool``'s effect is in the store."""
    if tool == "move_block":
        return store.event_items["p1"].start == NOW + 3 * H
    if tool == "remove_block":
        return "p1" not in store.event_items
    if tool == "complete_reminder":
        return store.reminder_items["r1"].completed
    return "r1" not in store.reminder_items


@pytest.mark.anyio
@pytest.mark.parametrize("tool", sorted(_WRITES))
async def test_a_write_that_raised_after_landing_is_executed_and_adopted(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message], tool: str
) -> None:
    store = _ppma_items()
    link = _link(store, tmp_path, ppma)
    try:
        await link.sync()
        ppma.posted.clear()
        method, payload = _WRITES[tool]
        store.method = method
        outcome = await _outcome(link, ppma, command(tool, payload))
        assert outcome["status"] == "executed"  # the hook read the item back
        assert _landed(store, tool)
        ppma.posted.clear()
        assert await link.sync() == 0  # adopted: PPMA's own change is not news
    finally:
        link.close()


@pytest.mark.anyio
@pytest.mark.parametrize("tool", sorted(_WRITES))
async def test_a_write_that_never_landed_is_failed_and_not_repeated(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message], tool: str
) -> None:
    store = _ppma_items()
    link = _link(store, tmp_path, ppma)
    try:
        await link.sync()
        method, payload = _WRITES[tool]
        store.method, store.landed = method, False
        outcome = await _outcome(link, ppma, command(tool, payload))
        assert outcome["status"] == "failed"
        assert "was not repeated" in str(outcome["detail"])
        assert "EventKit stopped answering" in str(outcome["detail"])
        assert not _landed(store, tool)
    finally:
        link.close()


@pytest.mark.anyio
@pytest.mark.parametrize("tool", sorted(_WRITES))
@pytest.mark.parametrize("landed", [True, False])
async def test_a_command_left_started_by_a_crash_is_reconciled_on_restart(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message], tool: str, landed: bool
) -> None:
    store = _ppma_items()
    link = _link(store, tmp_path, ppma)
    method, payload = _WRITES[tool]
    request = command(tool, payload)
    try:
        await link.sync()
        store.method, store.landed = method, landed
        store.error = asyncio.CancelledError()  # the process died: no outcome was recorded
        with pytest.raises(asyncio.CancelledError):
            await link.runtime._handle_command(request)
        assert link.runtime.recorded_outcome(request.id) is None
    finally:
        link.close()
    restarted = _link(store, tmp_path, ppma)
    try:
        await restarted.runtime._recover()
        outcome = restarted.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == ("executed" if landed else "failed")
        assert _landed(store, tool) is landed  # never run a second time
        ppma.posted.clear()
        assert await restarted.sync() == 0
    finally:
        restarted.close()


@pytest.mark.anyio
async def test_a_move_whose_span_differs_from_what_landed_is_not_executed(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = _ppma_items()
    link = _link(store, tmp_path, ppma)
    try:
        await link.sync()
        store.method, store.landed = "move_event", False
        store.event_items["p1"] = replace(store.event_items["p1"], end=NOW + 4 * H)
        outcome = await _outcome(link, ppma, command("move_block", _WRITES["move_block"][1]))
        assert outcome["status"] == "failed"  # same end, other start: not this move
    finally:
        link.close()


@pytest.mark.anyio
async def test_a_landed_move_in_a_switched_on_calendar_reconciles_before_the_scope_is_read(
    ppma: FakePpma, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = _Interrupted(events=[dentist(calendar_id="cal-1")], clock=lambda: NOW)
    store.set_allowed({"cal-1"})  # the owner switched the user's calendar on
    link = _link(store, tmp_path, ppma)
    request = _move(command, "u1")
    try:
        await link.sync()
        store.method, store.error = "move_event", asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await link.runtime._handle_command(request)
    finally:
        link.close()
    store.set_allowed(())  # restarted: no switch read from PPMA yet
    restarted = _link(store, tmp_path, ppma)
    try:
        await restarted.runtime._recover()
        outcome = restarted.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert restarted.state.snapshot.events["u1"].start == NOW + 3 * H
    finally:
        restarted.close()
