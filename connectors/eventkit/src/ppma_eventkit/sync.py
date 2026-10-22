"""Turn what Calendar and Reminders look like now into the events PPMA hears (pure).

A snapshot is the items in the sensing window. Comparing two snapshots gives the changes. An item
that left the window but still exists (an event now in the past, an old completed reminder) is
dropped quietly; only a vanished item is ``removed``. Changes to items PPMA created carry the
creating command as their cause, so PPMA can tell its own work from the user's (echo
suppression, PPMA#402).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma_eventkit.manifest import APP
from ppma_eventkit.store import Event, Reminder


@dataclass
class Snapshot:
    """The items PPMA last heard about, by id."""

    events: dict[str, Event] = field(default_factory=dict)
    reminders: dict[str, Reminder] = field(default_factory=dict)


@dataclass(frozen=True)
class Change:
    """One event to send: its type, payload, when it happened, and the command behind it."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime
    caused_by: str | None = None


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def event_payload(item: Event) -> dict[str, Any]:
    """The wire payload of an ``eventkit.event_*`` event (manifest ``EVENT_FIELDS``)."""
    return {
        "id": item.id,
        "title": item.title,
        "start": _time(item.start),
        "end": _time(item.end),
        "all_day": item.all_day,
        "calendar": item.calendar,
        "location": item.location,
        "ppma": item.ppma,
        "writable": item.writable,
        "calendar_id": item.calendar_id,
    }


def _same_fact(
    before: Event, after: Event, reveal: tuple[datetime, datetime] | None = None
) -> bool:
    """Whether two reads of an event say the same, ignoring ``writable``.

    The owner's switch changes ``writable`` on every event of a calendar at once; that is a
    setting, not news, so it is not reported as a change of each event. Only events starting
    inside ``reveal`` (``(from, until)``, right after a flip) are compared with ``writable``, so
    what PPMA is about to plan around is corrected; past events are left alone.
    """
    unsaved = {"calendar_id": None} if not before.calendar_id else {}
    """The saved snapshot does not keep ``calendar_id`` (nor ``writable``): a snapshot loaded from
    disk, after an upgrade or a restart, reads it as empty, which is not a change."""
    if reveal is not None and reveal[0] <= after.start < reveal[1]:
        masked = {**unsaved}
        return {**event_payload(before), **masked} == {**event_payload(after), **masked}
    mask = {**unsaved, "writable": None}
    return {**event_payload(before), **mask} == {**event_payload(after), **mask}


def reminder_payload(item: Reminder) -> dict[str, Any]:
    """The wire payload of an ``eventkit.reminder_*`` event (manifest ``REMINDER_FIELDS``)."""
    return {
        "id": item.id,
        "title": item.title,
        "list": item.list,
        "due": _time(item.due),
        "completed": item.completed,
        "ppma": item.ppma,
    }


def history(snapshot: Snapshot, now: datetime) -> list[Change]:
    """Everything in the window as ``*_added``, each at its creation time when known."""
    changes = [
        Change(f"{APP}.event_added", event_payload(e), e.created_at or now)
        for e in snapshot.events.values()
    ]
    changes += [
        Change(f"{APP}.reminder_added", reminder_payload(r), r.created_at or now)
        for r in snapshot.reminders.values()
    ]
    return sorted(changes, key=lambda change: change.occurred_at)


def diff(
    previous: Snapshot,
    current: Snapshot,
    *,
    still_exists: Callable[[str, str], bool],
    created_by: Mapping[str, str],
    now: datetime,
    reveal: tuple[datetime, datetime] | None = None,
) -> list[Change]:
    """Changes from ``previous`` to ``current``; ``still_exists(kind, id)`` asks the store."""
    changes: list[Change] = []

    def add(kind: str, verb: str, payload: dict[str, Any]) -> None:
        cause = created_by.get(payload["id"])
        changes.append(Change(f"{APP}.{kind}_{verb}", payload, now, cause))

    for item_id, event in current.events.items():
        before = previous.events.get(item_id)
        if before is None:
            add("event", "added", event_payload(event))
        elif not _same_fact(before, event, reveal):
            add("event", "changed", event_payload(event))
    for item_id, event in previous.events.items():
        if item_id not in current.events and not still_exists("event", item_id):
            add("event", "removed", event_payload(event))

    for item_id, reminder in current.reminders.items():
        old = previous.reminders.get(item_id)
        if old is None:
            add("reminder", "added", reminder_payload(reminder))
        elif reminder.completed and not old.completed:
            add("reminder", "completed", reminder_payload(reminder))
        elif reminder_payload(old) != reminder_payload(reminder):
            add("reminder", "changed", reminder_payload(reminder))
    for item_id, reminder in previous.reminders.items():
        if item_id not in current.reminders and not still_exists("reminder", item_id):
            add("reminder", "removed", reminder_payload(reminder))
    return changes
