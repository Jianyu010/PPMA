"""The connector's view of Calendar and Reminders: plain items and a small store interface.

EventKit stays behind :class:`Store`, so everything above it (sync, tools, pairing) is tested
offline against :class:`FakeStore` (PPMA invariant 12). ``macos.EventKitStore`` is the real one.
Writes only ever touch PPMA's own calendar and list; :func:`ppma_only` is the guard.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from typing import Protocol

PPMA_NAME = "PPMA"
"""Name of the calendar and the Reminders list the connector owns and writes to."""


@dataclass(frozen=True)
class Event:
    """One calendar event, metadata only (no notes, no attendee addresses)."""

    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    calendar: str
    location: str | None = None
    ppma: bool = False
    created_at: datetime | None = None


@dataclass(frozen=True)
class Reminder:
    """One reminder, metadata only."""

    id: str
    title: str
    list: str
    due: datetime | None = None
    completed: bool = False
    completed_at: datetime | None = None
    ppma: bool = False
    created_at: datetime | None = None


class NotPpmaItem(Exception):
    """A write targeted an item outside PPMA's own calendar or list."""


class NotFound(Exception):
    """The item no longer exists."""


class Store(Protocol):
    """Read everything, write only to PPMA's calendar and list. Calls are blocking."""

    def events(self, start: datetime, end: datetime) -> list[Event]: ...
    def event(self, item_id: str) -> Event | None: ...
    def reminders(self, completed_since: datetime) -> list[Reminder]: ...
    def reminder(self, item_id: str) -> Reminder | None: ...
    def add_event(
        self, title: str, start: datetime, end: datetime, location: str | None
    ) -> Event: ...
    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event: ...
    def remove_event(self, item_id: str) -> None: ...
    def add_reminder(self, title: str, due: datetime | None) -> Reminder: ...
    def complete_reminder(self, item_id: str) -> Reminder: ...
    def remove_reminder(self, item_id: str) -> None: ...


def ppma_only[T: (Event, Reminder)](item: T | None) -> T:
    """Return ``item`` if it is PPMA's own, else raise (the own-space rule, PPMA#402)."""
    if item is None:
        raise NotFound("The item no longer exists.")
    if not item.ppma:
        raise NotPpmaItem(f"Only items in the {PPMA_NAME} calendar or list can be changed.")
    return item


class FakeStore:
    """In-memory Calendar and Reminders for tests; the user's side is edited directly."""

    def __init__(
        self,
        events: Iterable[Event] = (),
        reminders: Iterable[Reminder] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.event_items = {item.id: item for item in events}
        self.reminder_items = {item.id: item for item in reminders}
        self.clock = clock
        self._ids = count(1)

    def _id(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    def events(self, start: datetime, end: datetime) -> list[Event]:
        return [e for e in self.event_items.values() if e.end > start and e.start < end]

    def event(self, item_id: str) -> Event | None:
        return self.event_items.get(item_id)

    def reminders(self, completed_since: datetime) -> list[Reminder]:
        return [
            r
            for r in self.reminder_items.values()
            if not r.completed or (r.completed_at is not None and r.completed_at >= completed_since)
        ]

    def reminder(self, item_id: str) -> Reminder | None:
        return self.reminder_items.get(item_id)

    def add_event(self, title: str, start: datetime, end: datetime, location: str | None) -> Event:
        item = Event(self._id("e"), title, start, end, False, PPMA_NAME, location, ppma=True)
        self.event_items[item.id] = item
        return item

    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        item = replace(ppma_only(self.event(item_id)), start=start, end=end)
        self.event_items[item_id] = item
        return item

    def remove_event(self, item_id: str) -> None:
        ppma_only(self.event(item_id))
        del self.event_items[item_id]

    def add_reminder(self, title: str, due: datetime | None) -> Reminder:
        item = Reminder(self._id("r"), title, PPMA_NAME, due, ppma=True)
        self.reminder_items[item.id] = item
        return item

    def complete_reminder(self, item_id: str) -> Reminder:
        item = ppma_only(self.reminder(item_id))
        done = replace(item, completed=True, completed_at=self.clock())
        self.reminder_items[item_id] = done
        return done

    def remove_reminder(self, item_id: str) -> None:
        ppma_only(self.reminder(item_id))
        del self.reminder_items[item_id]
