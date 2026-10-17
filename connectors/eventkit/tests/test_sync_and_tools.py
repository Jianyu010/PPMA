"""Snapshot diffs, free-time computation and the manifest, on the fake store."""

from datetime import UTC, datetime, timedelta

from ppma_eventkit.manifest import MANIFEST
from ppma_eventkit.store import Event, Reminder
from ppma_eventkit.sync import Snapshot, diff
from ppma_eventkit.tools import FreeTime, free_slots

H = timedelta(hours=1)
NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)


def user_event(item_id: str = "u1", start_in: timedelta = H) -> Event:
    return Event(item_id, "Dentist", NOW + start_in, NOW + start_in + H, False, "Home")


def test_diff_reports_added_changed_and_removed() -> None:
    before = Snapshot({"u1": user_event(), "u2": user_event("u2")}, {})
    moved = user_event(start_in=2 * H)
    after = Snapshot({"u1": moved, "u3": user_event("u3")}, {})
    changes = diff(before, after, still_exists=lambda *_: False, created_by={}, now=NOW)
    assert sorted((c.type, c.payload["id"]) for c in changes) == [
        ("eventkit.event_added", "u3"),
        ("eventkit.event_changed", "u1"),
        ("eventkit.event_removed", "u2"),
    ]


def test_an_item_that_left_the_window_is_not_removed() -> None:
    before = Snapshot({"old": user_event("old", -40 * 24 * H)}, {})
    changes = diff(before, Snapshot(), still_exists=lambda *_: True, created_by={}, now=NOW)
    assert changes == []


def test_a_completed_reminder_is_reported_as_completed() -> None:
    open_ = Reminder("r1", "Call mum", "Home")
    done = Reminder("r1", "Call mum", "Home", completed=True, completed_at=NOW)
    changes = diff(
        Snapshot({}, {"r1": open_}),
        Snapshot({}, {"r1": done}),
        still_exists=lambda *_: True,
        created_by={},
        now=NOW,
    )
    assert [c.type for c in changes] == ["eventkit.reminder_completed"]


def test_a_change_to_ppma_work_names_the_command_that_made_it() -> None:
    mine = Event("p1", "Focus", NOW, NOW + H, False, "PPMA", ppma=True)
    later = Event("p1", "Focus", NOW + H, NOW + 2 * H, False, "PPMA", ppma=True)
    changes = diff(
        Snapshot({"p1": mine}, {}),
        Snapshot({"p1": later}, {}),
        still_exists=lambda *_: True,
        created_by={"p1": "CMD"},
        now=NOW,
    )
    assert [(c.type, c.caused_by) for c in changes] == [("eventkit.event_changed", "CMD")]


def test_free_time_skips_busy_and_all_day_events() -> None:
    events = [
        user_event(),  # 10:00-11:00
        Event("a", "Holiday", NOW, NOW + 24 * H, True, "Home"),
    ]
    span = FreeTime(start=NOW, end=NOW + 3 * H, min_minutes=30)
    assert free_slots(events, span) == [
        {"start": NOW.isoformat(), "end": (NOW + H).isoformat()},
        {"start": (NOW + 2 * H).isoformat(), "end": (NOW + 3 * H).isoformat()},
    ]


def test_the_manifest_has_no_outward_tool() -> None:
    names = {tool.name for tool in MANIFEST.tools}
    assert names == {
        f"eventkit.{n}"
        for n in (
            "add_block",
            "move_block",
            "remove_block",
            "add_reminder",
            "complete_reminder",
            "remove_reminder",
            "find_free_time",
        )
    }
    assert all(tool.effect.value != "external" for tool in MANIFEST.tools)


def test_every_event_is_labelled_personal_for_the_flow_policy() -> None:
    assert {event.sensitivity for event in MANIFEST.emits} == {"personal"}
