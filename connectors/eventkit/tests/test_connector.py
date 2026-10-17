"""History import, live changes, echo suppression and at-most-once commands, on a fake PPMA."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_contracts.envelope import Message
from ppma_eventkit.client import Frame
from ppma_eventkit.connector import Connector
from ppma_eventkit.state import StateFile
from ppma_eventkit.store import Event, FakeStore, Reminder

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)


def connector(store: FakeStore, tmp_path: Path) -> Connector:
    return Connector(store, StateFile(tmp_path / "state.json"), clock=lambda: NOW)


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


@pytest.mark.anyio
async def test_first_link_imports_history_as_one_session(ppma: Any, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()], reminders=[Reminder("r1", "Call mum", "Home")])
    count = await connector(store, tmp_path).sync(ppma.client())
    assert count == 2
    assert ppma.types() == [
        "import.started",
        "eventkit.event_added",
        "eventkit.reminder_added",
        "import.finished",
    ]
    session = ppma.posted[0]["payload"]["import_id"]
    assert {m["correlation_id"] for m in ppma.posted} == {session}
    assert ppma.posted[1]["occurred_at"].startswith("2026-10-09")  # creation time, not now


@pytest.mark.anyio
async def test_a_long_history_is_posted_in_contract_sized_batches(
    ppma: Any, tmp_path: Path
) -> None:
    store = FakeStore(events=[dentist(id=f"u{n}") for n in range(250)])
    assert await connector(store, tmp_path).sync(ppma.client()) == 250
    assert len(ppma.posted) == 252
    assert max(ppma.batch_sizes) == 100


@pytest.mark.anyio
async def test_after_history_only_changes_are_posted(ppma: Any, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    link = connector(store, tmp_path)
    await link.sync(ppma.client())
    ppma.posted.clear()
    assert await link.sync(ppma.client()) == 0
    store.event_items["u1"] = dentist(start=NOW + 3 * H, end=NOW + 4 * H)
    await link.sync(ppma.client())
    assert ppma.types() == ["eventkit.event_changed"]
    assert ppma.posted[0].get("correlation_id") is None


@pytest.mark.anyio
async def test_a_restart_does_not_report_everything_again(ppma: Any, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    await connector(store, tmp_path).sync(ppma.client())
    ppma.posted.clear()
    assert await connector(store, tmp_path).sync(ppma.client()) == 0


@pytest.mark.anyio
async def test_ppmas_own_block_is_not_news_but_a_user_edit_names_its_command(
    ppma: Any, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = connector(store, tmp_path)
    client = ppma.client()
    await link.sync(client)
    add = command(
        "add_block",
        {"title": "Run", "start": (NOW + H).isoformat(), "end": (NOW + 2 * H).isoformat()},
    )
    await link.handle(client, Frame("7", add))
    outcome = ppma.posted[-1]
    assert outcome["type"] == "command.outcome"
    assert outcome["causation_id"] == add.id
    assert outcome["payload"]["status"] == "executed"
    ppma.posted.clear()

    assert await link.sync(client) == 0  # the block PPMA made is not reported back
    block = next(iter(store.event_items))
    store.event_items[block] = store.event_items[block].__class__(
        **{**store.event_items[block].__dict__, "start": NOW + 2 * H, "end": NOW + 3 * H}
    )
    await link.sync(client)
    assert [(m["type"], m["causation_id"]) for m in ppma.posted] == [
        ("eventkit.event_changed", add.id)
    ]


@pytest.mark.anyio
async def test_a_redelivered_command_runs_once_with_the_same_outcome(
    ppma: Any, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = connector(store, tmp_path)
    client = ppma.client()
    add = command("add_reminder", {"title": "Stretch", "due": (NOW + H).isoformat()})
    await link.handle(client, Frame("1", add))
    await connector(store, tmp_path).handle(client, Frame("1", add))  # after a restart too
    assert len(store.reminder_items) == 1
    first, second = ppma.posted
    assert first == second
    assert json.loads((tmp_path / "state.json").read_text())["cursor"] == "1"


@pytest.mark.anyio
async def test_the_stream_resumes_from_the_saved_cursor(
    ppma: Any, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = connector(store, tmp_path)
    client = ppma.client()
    add = command("add_reminder", {"title": "Stretch"})
    ppma.frames = [f"id: 42\ndata: {add.model_dump_json()}\n\n"]
    async for frame in client.frames(link.state.cursor):
        await link.handle(client, frame)
    assert link.state.cursor == "42"
    async for _ in client.frames(link.state.cursor):
        pass
    assert ppma.stream_headers[-1]["last-event-id"] == "42"


@pytest.mark.anyio
async def test_messages_for_other_apps_or_events_are_ignored(
    ppma: Any, tmp_path: Path, command: Callable[..., Message]
) -> None:
    link = connector(FakeStore(), tmp_path)
    other = command("add_reminder", {"title": "x"}).model_copy(update={"target": "mail"})
    await link.handle(ppma.client(), Frame(None, other))
    assert ppma.posted == []


@pytest.mark.anyio
async def test_a_failed_post_is_retried_with_the_same_ids(ppma: Any, tmp_path: Path) -> None:
    store = FakeStore(events=[dentist()])
    link = connector(store, tmp_path)
    ppma.fail_posts = 1
    with pytest.raises(httpx.HTTPStatusError):
        await link.sync(ppma.client())
    tried = list(ppma.attempted)
    link = connector(store, tmp_path)  # a restart: only the saved state carries over
    await link.sync(ppma.client())
    assert [m["id"] for m in ppma.posted] == tried  # same import, same ids: PPMA dedupes
    assert ppma.types().count("import.started") == 1

    ppma.posted.clear()
    store.event_items["u1"] = dentist(title="Dentist (moved)")
    ppma.fail_posts = 1
    with pytest.raises(httpx.HTTPStatusError):
        await link.sync(ppma.client())
    await link.sync(ppma.client())
    assert ppma.types() == ["eventkit.event_changed"]  # reported once, not twice


@pytest.mark.anyio
async def test_an_unreadable_frame_is_skipped_and_the_stream_moves_on(
    ppma: Any, tmp_path: Path, command: Callable[..., Message]
) -> None:
    store = FakeStore()
    link = connector(store, tmp_path)
    client = ppma.client()
    add = command("add_reminder", {"title": "Stretch"})
    ppma.frames = ["id: 1\ndata: {not json\n\n", f"id: 2\ndata: {add.model_dump_json()}\n\n"]
    async for frame in client.frames(link.state.cursor):
        await link.handle(client, frame)
    assert link.state.cursor == "2"
    assert len(store.reminder_items) == 1
