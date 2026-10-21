"""Snapshot diffs and payloads: what changed in Calendar and To Do becomes PPMA events."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma_outlook.store import Event, Task
from ppma_outlook.sync import Snapshot, diff, event_payload, history, task_payload

H = timedelta(hours=1)
NOW = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def user_event(item_id: str = "u1", start_in: timedelta = H) -> Event:
    return Event(item_id, "Dentist", NOW + start_in, NOW + start_in + H, False, "Home")


async def never(_: str, __: str) -> bool:
    return False


async def always(_: str, __: str) -> bool:
    return True


def test_event_payload_is_the_manifest_shape() -> None:
    item = Event("e1", "Focus", NOW, NOW + H, False, "PPMA", "Desk", ppma=True)
    assert event_payload(item) == {
        "id": "e1",
        "title": "Focus",
        "start": NOW.isoformat(),
        "end": (NOW + H).isoformat(),
        "all_day": False,
        "calendar": "PPMA",
        "location": "Desk",
        "ppma": True,
    }


def test_task_payload_is_the_reminder_wire_shape() -> None:
    item = Task("t1", "Call mum", "Home", due=NOW, completed=True, completed_at=NOW, list_id="l1")
    assert task_payload(item) == {
        "id": "t1",
        "title": "Call mum",
        "list": "Home",
        "due": NOW.isoformat(),
        "completed": True,
        "ppma": False,
    }


@pytest.mark.anyio
async def test_diff_reports_added_changed_and_removed() -> None:
    before = Snapshot({"u1": user_event(), "u2": user_event("u2")}, {})
    moved = user_event(start_in=2 * H)
    after = Snapshot({"u1": moved, "u3": user_event("u3")}, {})
    changes = await diff(before, after, still_exists=never, created_by={}, now=NOW)
    assert sorted((c.type, c.payload["id"]) for c in changes) == [
        ("outlook.event_added", "u3"),
        ("outlook.event_changed", "u1"),
        ("outlook.event_removed", "u2"),
    ]


@pytest.mark.anyio
async def test_a_task_change_is_reported_as_a_reminder_change() -> None:
    open_ = Task("t1", "Call mum", "Home", list_id="l1")
    renamed = Task("t1", "Call dad", "Home", list_id="l1")
    before = Snapshot({}, {"t1": open_, "t2": Task("t2", "Call them", "Home", list_id="l1")})
    after = Snapshot({}, {"t1": renamed, "t3": Task("t3", "Call her", "Home", list_id="l1")})
    changes = await diff(before, after, still_exists=never, created_by={}, now=NOW)
    assert sorted((c.type, c.payload["id"]) for c in changes) == [
        ("outlook.reminder_added", "t3"),
        ("outlook.reminder_changed", "t1"),
        ("outlook.reminder_removed", "t2"),
    ]


@pytest.mark.anyio
async def test_an_item_that_left_the_window_is_not_removed() -> None:
    old = Event(
        "old", "Gone", NOW - timedelta(days=40), NOW - timedelta(days=40) + H, False, "Home"
    )
    before = Snapshot({"old": old}, {})
    changes = await diff(before, Snapshot(), still_exists=always, created_by={}, now=NOW)
    assert changes == []


@pytest.mark.anyio
async def test_a_completed_task_is_reported_as_completed() -> None:
    open_ = Task("t1", "Call mum", "Home", list_id="l1")
    done = Task("t1", "Call mum", "Home", completed=True, completed_at=NOW, list_id="l1")
    changes = await diff(
        Snapshot({}, {"t1": open_}),
        Snapshot({}, {"t1": done}),
        still_exists=always,
        created_by={},
        now=NOW,
    )
    assert [c.type for c in changes] == ["outlook.reminder_completed"]


@pytest.mark.anyio
async def test_a_change_to_ppma_work_names_the_command_that_made_it() -> None:
    mine = Event("p1", "Focus", NOW, NOW + H, False, "PPMA", ppma=True)
    later = Event("p1", "Focus", NOW + H, NOW + 2 * H, False, "PPMA", ppma=True)
    changes = await diff(
        Snapshot({"p1": mine}, {}),
        Snapshot({"p1": later}, {}),
        still_exists=always,
        created_by={"p1": "CMD"},
        now=NOW,
    )
    assert [(c.type, c.caused_by) for c in changes] == [("outlook.event_changed", "CMD")]


def test_history_is_every_item_added_at_its_own_creation_time() -> None:
    older = Event("e1", "First", NOW - 2 * H, NOW - H, False, "Home", created_at=NOW - 2 * H)
    newer = Task("t1", "Call mum", "Home", created_at=NOW - H, list_id="l1")
    undated = Event("e2", "Sometime", NOW, NOW + H, False, "Home")
    changes = history(Snapshot({"e1": older, "e2": undated}, {"t1": newer}), NOW)
    assert [(c.type, c.payload["id"], c.occurred_at) for c in changes] == [
        ("outlook.event_added", "e1", NOW - 2 * H),
        ("outlook.reminder_added", "t1", NOW - H),
        ("outlook.event_added", "e2", NOW),
    ]


def test_history_names_no_cause() -> None:
    item = Event("e1", "First", NOW, NOW + H, False, "Home", created_at=NOW - 2 * H)
    assert all(change.caused_by is None for change in history(Snapshot({"e1": item}, {}), NOW))
