"""Turn what Calendar and To Do look like now into the events PPMA hears (pure).

A snapshot is the items in the sensing window. Comparing two snapshots gives the changes. An item
that left the window but still exists (an event now in the past, an old completed task) is
dropped quietly; only a vanished item is ``removed``. Asking whether a missing item still exists
means a Graph request, so :func:`diff` awaits its ``still_exists`` callback. Changes to items
PPMA created carry the creating command as their cause, so PPMA can tell its own work from the
user's (echo suppression, PPMA#411).
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma_outlook.manifest import APP
from ppma_outlook.store import Event, Task


@dataclass
class Snapshot:
    """The items PPMA last heard about, by id."""

    events: dict[str, Event] = field(default_factory=dict)
    tasks: dict[str, Task] = field(default_factory=dict)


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
    """The wire payload of an ``outlook.event_*`` event (manifest ``EVENT_FIELDS``)."""
    return {
        "id": item.id,
        "title": item.title,
        "start": _time(item.start),
        "end": _time(item.end),
        "all_day": item.all_day,
        "calendar": item.calendar,
        "location": item.location,
        "ppma": item.ppma,
    }


def task_payload(item: Task) -> dict[str, Any]:
    """The wire payload of an ``outlook.reminder_*`` event (manifest ``REMINDER_FIELDS``)."""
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
        Change(f"{APP}.reminder_added", task_payload(t), t.created_at or now)
        for t in snapshot.tasks.values()
    ]
    return sorted(changes, key=lambda change: change.occurred_at)


async def diff(
    previous: Snapshot,
    current: Snapshot,
    *,
    still_exists: Callable[[str, str], Awaitable[bool]],
    created_by: Mapping[str, str],
    now: datetime,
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
        elif event_payload(before) != event_payload(event):
            add("event", "changed", event_payload(event))
    for item_id, event in previous.events.items():
        if item_id not in current.events and not await still_exists("event", item_id):
            add("event", "removed", event_payload(event))

    for item_id, task in current.tasks.items():
        old = previous.tasks.get(item_id)
        if old is None:
            add("reminder", "added", task_payload(task))
        elif task.completed and not old.completed:
            add("reminder", "completed", task_payload(task))
        elif task_payload(old) != task_payload(task):
            add("reminder", "changed", task_payload(task))
    for item_id, task in previous.tasks.items():
        if item_id not in current.tasks and not await still_exists("task", item_id):
            add("reminder", "removed", task_payload(task))
    return changes
