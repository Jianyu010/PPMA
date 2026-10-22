"""The connector's view of Calendar and Reminders: plain items and a small store interface.

EventKit stays behind :class:`Store`, so everything above it (sync, tools, pairing) is tested
offline against :class:`FakeStore` (PPMA invariant 12). ``macos.EventKitStore`` is the real one.
Writes touch PPMA's own calendar and list, and, for events, a calendar the owner switched on in
PPMA's Privacy panel (ADR-0037 Amendment 1); :func:`ppma_only` is the guard.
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
    calendar_id: str = ""
    writable: bool = False
    """PPMA may change it: it is in PPMA's calendar, or the owner switched its calendar on."""


@dataclass(frozen=True)
class CalendarInfo:
    """One calendar PPMA could write to: its identifier, title and the account it syncs from."""

    id: str
    title: str
    account: str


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
    list_id: str = ""
    """The list's identifier: two lists in different accounts may share a title."""


@dataclass(frozen=True)
class ListInfo:
    """One Reminders list: its identifier (the key) and its title (for display)."""

    id: str
    title: str


def check_report(
    *,
    access: object,
    calendars: int | None,
    events: int | None,
    lists: Iterable[ListInfo] | None,
    reminders: Iterable[Reminder] | None,
    ppma_calendar: bool | None,
    ppma_list: bool | None,
) -> dict[str, object]:
    """What ``ppma-eventkit --check`` prints: counts only, lists keyed by identifier.

    ``None`` is what this process may not see (calendars or reminders without full access): the
    report then still says which access is missing.
    """
    if lists is None or reminders is None:
        reminder_counts: dict[str, object] = dict.fromkeys(
            (
                "reminder_lists",
                "open_reminders",
                "completed_reminders_since_start",
                "reminders_per_list",
            ),
        )
    else:
        lists = list(lists)
        reminders = list(reminders)
        reminder_counts = {
            "reminder_lists": len(lists),
            "open_reminders": sum(not r.completed for r in reminders),
            "completed_reminders_since_start": sum(r.completed for r in reminders),
            "reminders_per_list": {
                info.id: {
                    "title": info.title,
                    "reminders": sum(r.list_id == info.id for r in reminders),
                    "open": sum(r.list_id == info.id and not r.completed for r in reminders),
                    "completed": sum(r.list_id == info.id and r.completed for r in reminders),
                }
                for info in lists
            },
        }
    return {
        "access": access,
        "calendars": calendars,
        "events_in_window": events,
        **reminder_counts,
        "ppma_calendar_exists": ppma_calendar,
        "ppma_list_exists": ppma_list,
    }


class NotPpmaItem(Exception):
    """A write targeted an item outside PPMA's own space and the calendars the owner allowed."""


class NotFound(Exception):
    """The item no longer exists."""


class Store(Protocol):
    """Read everything, write only to PPMA's calendar and list. Calls are blocking."""

    def events(self, start: datetime, end: datetime) -> list[Event]: ...
    def event(self, item_id: str) -> Event | None: ...
    def reminders(self, completed_since: datetime) -> list[Reminder]: ...
    def reminder(self, item_id: str) -> Reminder | None: ...
    def calendars(self) -> list[CalendarInfo]: ...
    def set_allowed(self, calendar_ids: Iterable[str]) -> None: ...
    def add_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None,
        calendar_id: str | None = None,
    ) -> Event: ...
    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event: ...
    def remove_event(self, item_id: str) -> None: ...
    def add_reminder(self, title: str, due: datetime | None) -> Reminder: ...
    def complete_reminder(self, item_id: str) -> Reminder: ...
    def remove_reminder(self, item_id: str) -> None: ...
    def check(self, start: datetime, end: datetime) -> dict[str, object]: ...


def ppma_only[T: (Event, Reminder)](item: T | None) -> T:
    """Return ``item`` if PPMA may change it, else raise (the own-space rule, PPMA#402).

    An event also passes when the owner switched its calendar on (``writable``).
    """
    if item is None:
        raise NotFound("The item no longer exists.")
    if not (item.ppma or (isinstance(item, Event) and item.writable)):
        raise NotPpmaItem(
            f"Only items in the {PPMA_NAME} calendar or list, or in a calendar the owner "
            "allowed in PPMA's Privacy panel, can be changed."
        )
    return item


FAKE_PPMA_LIST = ListInfo("fake-ppma-list", PPMA_NAME)
FAKE_PPMA_CALENDAR = CalendarInfo("fake-ppma-calendar", PPMA_NAME, "iCloud")


class FakeStore:
    """In-memory Calendar and Reminders for tests; the user's side is edited directly."""

    def __init__(
        self,
        events: Iterable[Event] = (),
        reminders: Iterable[Reminder] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lists: Iterable[ListInfo] = (),
    ) -> None:
        self.event_items = {item.id: item for item in events}
        self.reminder_items = {item.id: item for item in reminders}
        self.lists = [FAKE_PPMA_LIST, *lists]
        self.calendar_infos: list[CalendarInfo] = []
        self.allowed: frozenset[str] = frozenset()
        self.clock = clock
        self._ids = count(1)

    def check(self, start: datetime, end: datetime) -> dict[str, object]:
        """The same report as the real store's, on the in-memory items (no calendar access)."""
        events = self.events(start, end)
        return check_report(
            access="fake",
            calendars=len({e.calendar for e in self.event_items.values()} | {PPMA_NAME}),
            events=len(events),
            lists=self.lists,
            reminders=self.reminders(start),
            ppma_calendar=True,
            ppma_list=True,
        )

    def _id(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    def _mark(self, item: Event) -> Event:
        return replace(item, writable=item.ppma or item.calendar_id in self.allowed)

    def calendars(self) -> list[CalendarInfo]:
        return list(self.calendar_infos)

    def set_allowed(self, calendar_ids: Iterable[str]) -> None:
        self.allowed = frozenset(calendar_ids)

    def events(self, start: datetime, end: datetime) -> list[Event]:
        return [self._mark(e) for e in self.event_items.values() if e.end > start and e.start < end]

    def event(self, item_id: str) -> Event | None:
        item = self.event_items.get(item_id)
        return None if item is None else self._mark(item)

    def reminders(self, completed_since: datetime) -> list[Reminder]:
        return [
            r
            for r in self.reminder_items.values()
            if not r.completed or (r.completed_at is not None and r.completed_at >= completed_since)
        ]

    def reminder(self, item_id: str) -> Reminder | None:
        return self.reminder_items.get(item_id)

    def add_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None,
        calendar_id: str | None = None,
    ) -> Event:
        if calendar_id is None or calendar_id == FAKE_PPMA_CALENDAR.id:
            item = Event(self._id("e"), title, start, end, False, PPMA_NAME, location, ppma=True)
        else:
            if calendar_id not in self.allowed:
                raise NotPpmaItem("That calendar is not one the owner allowed PPMA to change.")
            info = next((c for c in self.calendar_infos if c.id == calendar_id), None)
            if info is None:
                raise NotFound("That calendar no longer exists.")
            item = Event(
                self._id("e"), title, start, end, False, info.title, location, calendar_id=info.id
            )
        self.event_items[item.id] = item
        return self._mark(item)

    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        item = replace(ppma_only(self.event(item_id)), start=start, end=end)
        self.event_items[item_id] = item
        return item

    def remove_event(self, item_id: str) -> None:
        ppma_only(self.event(item_id))
        del self.event_items[item_id]

    def add_reminder(self, title: str, due: datetime | None) -> Reminder:
        item = Reminder(self._id("r"), title, PPMA_NAME, due, ppma=True, list_id=FAKE_PPMA_LIST.id)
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
