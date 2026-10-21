"""The command surface: writes land in PPMA's own space, adopt their result, reconcile."""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_outlook import local_state
from ppma_outlook.manifest import APP, MANIFEST
from ppma_outlook.store import PPMA_NAME, Event, FakeStore
from ppma_outlook.tools import AddBlock, AddReminder, FreeTime, free_slots, register, seconds_left

from .conftest import NOW, FakeAsker

H = timedelta(hours=1)


def user_event(item_id: str = "u1", start_in: timedelta = H) -> Event:
    """The user's own event, in their Home calendar."""
    return Event(item_id, "Dentist", NOW + start_in, NOW + start_in + H, False, "Home")


def build(
    path: Path, store: FakeStore, asker: FakeAsker | None = None
) -> tuple[AppRuntime, ContractClient, Any]:
    """A runtime over the manifest with the connector's tools registered on ``store``."""
    client = ContractClient(
        "http://127.0.0.1:8765",
        "app-token",
        space="me",
        app="outlook",
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(202, json={"accepted": []})
                if request.url.path.endswith("/messages")
                else httpx.Response(404)
            )
        ),
    )
    runtime = AppRuntime(MANIFEST, client, path, ManualClock(NOW))
    with runtime.transaction() as conn:
        local_state.prepare(conn)
        state = local_state.load_state(conn)
    register(runtime, store, state, asker or FakeAsker())
    return runtime, client, state


def block_payload(title: str = "Focus", at: int = 2) -> dict[str, str]:
    return {
        "title": title,
        "start": (NOW + at * H).isoformat(),
        "end": (NOW + (at + 1) * H).isoformat(),
    }


@pytest.mark.anyio
async def test_add_block_writes_the_ppma_calendar_and_adopts_it(
    tmp_path: Path, command: Any
) -> None:
    store = FakeStore(events=[user_event()], clock=lambda: NOW)
    runtime, client, state = build(tmp_path / "app.db", store)
    try:
        request = command("add_block", block_payload())
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["calendar"] == PPMA_NAME
        item_id = outcome.payload["result"]["id"]
        created = store.event_items[item_id]
        assert created.ppma
        assert state.snapshot.events[item_id] == created  # adopted: never news again
        assert state.created_by[item_id] == request.id
        assert len(store.event_items) == 2  # the user's own event untouched
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_writes_outside_the_ppma_space_are_refused_not_failed(
    tmp_path: Path, command: Any
) -> None:
    store = FakeStore(events=[user_event()], clock=lambda: NOW)
    runtime, client, _ = build(tmp_path / "app.db", store)
    try:
        moved = command(
            "move_block",
            {"id": "u1", "start": (NOW + 3 * H).isoformat(), "end": (NOW + 4 * H).isoformat()},
        )
        await runtime._handle_command(moved)
        outcome = runtime.recorded_outcome(moved.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert PPMA_NAME in str(outcome.payload["detail"])
        gone = command("remove_block", {"id": "nope"})
        await runtime._handle_command(gone)
        missing = runtime.recorded_outcome(gone.id)
        assert missing is not None
        assert missing.payload["status"] == "rejected"
        assert store.event_items["u1"].start == NOW + H  # untouched by both refusals
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_reminders_are_added_completed_and_removed(tmp_path: Path, command: Any) -> None:
    store = FakeStore(clock=lambda: NOW)
    runtime, client, state = build(tmp_path / "app.db", store)
    try:
        add = command("add_reminder", {"title": "Call mum", "due": (NOW + 2 * H).isoformat()})
        await runtime._handle_command(add)
        added = runtime.recorded_outcome(add.id)
        assert added is not None
        assert added.payload["status"] == "executed"
        item_id = added.payload["result"]["id"]
        assert added.payload["result"]["list"] == PPMA_NAME
        complete = command("complete_reminder", {"id": item_id})
        await runtime._handle_command(complete)
        done = runtime.recorded_outcome(complete.id)
        assert done is not None
        assert done.payload["status"] == "executed"
        assert done.payload["result"]["completed"] is True
        remove = command("remove_reminder", {"id": item_id})
        await runtime._handle_command(remove)
        gone = runtime.recorded_outcome(remove.id)
        assert gone is not None
        assert gone.payload["status"] == "executed"
        assert item_id not in state.snapshot.tasks  # the removal was adopted too
        assert item_id not in state.created_by
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_find_free_time_reports_the_gaps(tmp_path: Path, command: Any) -> None:
    store = FakeStore(events=[user_event(), user_event("u2", 2 * H)], clock=lambda: NOW)
    runtime, client, _ = build(tmp_path / "app.db", store)
    try:
        request = command(
            "find_free_time",
            {"start": NOW.isoformat(), "end": (NOW + 4 * H).isoformat(), "min_minutes": 30},
        )
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["result"]["slots"] == [
            {"start": NOW.isoformat(), "end": (NOW + H).isoformat()},
            {"start": (NOW + 3 * H).isoformat(), "end": (NOW + 4 * H).isoformat()},
        ]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_notify_shows_through_the_asker(tmp_path: Path) -> None:
    asker = FakeAsker()
    runtime, client, _ = build(tmp_path / "app.db", FakeStore(clock=lambda: NOW), asker)
    try:
        request = Message(
            id=new_ulid(),
            kind=Kind.COMMAND,
            type="ui.notify",
            space="me",
            source=Source(app="ppma", app_version="0.0.0"),
            target=APP,
            occurred_at=NOW,
            payload={"title": "Hello", "body": "World", "severity": "info"},
            confidence=0.9,
            rationale="test",
            decision_id=new_ulid(),
            expires_at=NOW + H,
        )
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert asker.notifications == [("Hello", "World", "update")]
        assert asker.refs == [request.id]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_interrupted_create_is_reconciled_by_its_marker(
    tmp_path: Path, command: Any
) -> None:
    class CrashedAfterWrite(FakeStore):
        """The process died between the upstream write and its outcome."""

        async def add_event(
            self, title: str, start: Any, end: Any, location: str | None, command_id: str
        ) -> Event:
            await super().add_event(title, start, end, location, command_id)
            raise asyncio.CancelledError()

    crashed = CrashedAfterWrite(clock=lambda: NOW)
    runtime, client, _ = build(tmp_path / "app.db", crashed)
    request = command("add_block", block_payload())
    try:
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    store = FakeStore(events=list(crashed.event_items.values()), clock=lambda: NOW)
    store.commands.update(crashed.commands)  # the marker travels on the item upstream
    runtime, client, state = build(tmp_path / "app.db", store)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"  # found by its marker, not re-run
        assert len(store.event_items) == 1
        item_id = outcome.payload["result"]["id"]
        assert state.created_by[item_id] == request.id  # adopted: no echo next poll
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_create_that_never_landed_is_not_repeated(tmp_path: Path, command: Any) -> None:
    class CrashedBeforeWrite(FakeStore):
        """The process died before any effect reached the store."""

        async def add_event(self, *args: Any, **kwargs: Any) -> Event:
            raise asyncio.CancelledError()

    runtime, client, _ = build(tmp_path / "app.db", CrashedBeforeWrite(clock=lambda: NOW))
    request = command("add_block", block_payload())
    try:
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, _ = build(tmp_path / "app.db", FakeStore(clock=lambda: NOW))
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "not repeated" in str(outcome.payload["detail"])
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_interrupted_move_is_reconciled_by_what_landed(
    tmp_path: Path, command: Any
) -> None:
    class CrashedAfterMove(FakeStore):
        async def move_event(self, item_id: str, start: Any, end: Any) -> Event:
            await super().move_event(item_id, start, end)
            raise asyncio.CancelledError()

    store = CrashedAfterMove(clock=lambda: NOW)
    runtime, client, _ = build(tmp_path / "app.db", store)
    try:
        add = command("add_block", block_payload())
        await runtime._handle_command(add)
        added = runtime.recorded_outcome(add.id)
        assert added is not None
        item_id = added.payload["result"]["id"]
        moved = command(
            "move_block",
            {"id": item_id, "start": (NOW + 4 * H).isoformat(), "end": (NOW + 5 * H).isoformat()},
        )
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(moved)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, state = build(
        tmp_path / "app.db", FakeStore(events=list(store.event_items.values()), clock=lambda: NOW)
    )
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(moved.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        item_id = outcome.payload["result"]["id"]
        assert state.snapshot.events[item_id].start == NOW + 4 * H
    finally:
        runtime.close()
        await client.aclose()


def test_free_slots_skip_all_day_events() -> None:
    events = [user_event(), Event("a", "Holiday", NOW, NOW + 24 * H, True, "Home")]
    span = FreeTime(start=NOW, end=NOW + 3 * H, min_minutes=30)
    assert free_slots(events, span) == [
        {"start": NOW.isoformat(), "end": (NOW + H).isoformat()},
        {"start": (NOW + 2 * H).isoformat(), "end": (NOW + 3 * H).isoformat()},
    ]


def test_command_times_are_kept_at_whole_seconds() -> None:
    half = timedelta(microseconds=500_000)
    args = AddBlock.model_validate(
        {
            "title": "Focus",
            "start": (NOW + half).isoformat(),
            "end": (NOW + H + half).isoformat(),
        }
    )
    assert (args.start, args.end) == (NOW, NOW + H)
    assert (
        AddReminder.model_validate({"title": "Call mum", "due": (NOW + half).isoformat()}).due
        == NOW
    )


@pytest.mark.anyio
async def test_sub_second_command_times_adopt_as_whole_seconds(
    tmp_path: Path, command: Any
) -> None:
    store = FakeStore(clock=lambda: NOW)
    runtime, client, state = build(tmp_path / "app.db", store)
    try:
        half = timedelta(microseconds=500_000)
        request = command(
            "add_block",
            {
                "title": "Focus",
                "start": (NOW + 2 * H + half).isoformat(),
                "end": (NOW + 3 * H + half).isoformat(),
            },
        )
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        item_id = outcome.payload["result"]["id"]
        assert state.snapshot.events[item_id].start == NOW + 2 * H
        assert outcome.payload["result"]["start"] == (NOW + 2 * H).isoformat()
    finally:
        runtime.close()
        await client.aclose()


def test_seconds_left_caps_and_never_goes_below_one_second() -> None:
    assert seconds_left(None, NOW, 30.0) == 30.0
    assert seconds_left(NOW + 5 * H, NOW, 30.0) == 30.0  # capped
    assert seconds_left(NOW + timedelta(seconds=3), NOW, 30.0) == 3.0
    assert seconds_left(NOW - timedelta(seconds=5), NOW, 30.0) == 1.0  # already past
