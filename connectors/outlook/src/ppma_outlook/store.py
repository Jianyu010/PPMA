"""The connector's view of Outlook Calendar and Microsoft To Do: plain items and a small store.

Microsoft Graph stays behind :class:`Store`, so everything above it (sync, tools, pairing) is
tested offline against :class:`FakeStore` (PPMA invariant 12). ``graph.GraphStore`` is the real
one. Writes only ever touch PPMA's own calendar and task list; :func:`ppma_only` is the guard.
Calls await, because every real read and write is a Graph request.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from typing import Protocol

PPMA_NAME = "PPMA"
"""Name of the calendar and the To Do list the connector owns and writes to."""


@dataclass(frozen=True)
class Event:
    """One calendar event, metadata only (no body, no attendee addresses)."""

    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    calendar: str
    """Name of the calendar the event is in."""
    location: str | None = None
    ppma: bool = False
    created_at: datetime | None = None
    calendar_id: str = ""
    """The calendar's Graph id: two calendars may share a title, and a write addresses one."""


@dataclass(frozen=True)
class Task:
    """One To Do task, metadata only."""

    id: str
    title: str
    list: str
    """Name of the task list the task is in."""
    due: datetime | None = None
    completed: bool = False
    completed_at: datetime | None = None
    ppma: bool = False
    created_at: datetime | None = None
    list_id: str = ""
    """The list's Graph id: a task is addressed only through its list."""


@dataclass(frozen=True)
class ListInfo:
    """One To Do list: its Graph id (the key) and its display name (for reports)."""

    id: str
    title: str


def check_report(
    *,
    access: object,
    calendars: int | None,
    events: int | None,
    lists: Iterable[ListInfo] | None,
    tasks: Iterable[Task] | None,
    ppma_calendar: bool | None,
    ppma_list: bool | None,
) -> dict[str, object]:
    """What ``ppma-outlook --check`` prints: counts only, lists keyed by id.

    ``None`` is what this process may not see (a tenant or scope that was refused): the report
    then still says which access is missing.
    """
    if lists is None or tasks is None:
        task_counts: dict[str, object] = dict.fromkeys(
            ("task_lists", "open_tasks", "completed_tasks_since_start", "tasks_per_list")
        )
    else:
        lists = list(lists)
        tasks = list(tasks)
        task_counts = {
            "task_lists": len(lists),
            "open_tasks": sum(not t.completed for t in tasks),
            "completed_tasks_since_start": sum(t.completed for t in tasks),
            "tasks_per_list": {
                info.id: {
                    "title": info.title,
                    "tasks": sum(t.list_id == info.id for t in tasks),
                    "open": sum(t.list_id == info.id and not t.completed for t in tasks),
                    "completed": sum(t.list_id == info.id and t.completed for t in tasks),
                }
                for info in lists
            },
        }
    return {
        "access": access,
        "calendars": calendars,
        "events_in_window": events,
        **task_counts,
        "ppma_calendar_exists": ppma_calendar,
        "ppma_list_exists": ppma_list,
    }


class NotPpmaItem(Exception):
    """A write targeted an item outside PPMA's own calendar or task list."""


class NotFound(Exception):
    """The item no longer exists in the space the write addressed."""


class Store(Protocol):
    """Read every calendar and list, write only to PPMA's own. Calls await."""

    async def events(self, start: datetime, end: datetime) -> list[Event]: ...
    async def event(self, item_id: str) -> Event | None: ...
    async def tasks(self, completed_since: datetime) -> list[Task]: ...
    async def task(self, item_id: str, list_id: str) -> Task | None: ...
    async def add_event(
        self, title: str, start: datetime, end: datetime, location: str | None, command_id: str
    ) -> Event: ...
    async def move_event(self, item_id: str, start: datetime, end: datetime) -> Event: ...
    async def remove_event(self, item_id: str) -> None: ...
    async def add_task(self, title: str, due: datetime | None, command_id: str) -> Task: ...
    async def complete_task(self, item_id: str) -> Task: ...
    async def remove_task(self, item_id: str) -> None: ...
    async def find_event_by_command(self, command_id: str) -> Event | None: ...
    async def find_task_by_command(self, command_id: str) -> Task | None: ...
    async def check(self, start: datetime, end: datetime) -> dict[str, object]: ...
    async def aclose(self) -> None:
        """Release what the store holds (an HTTP client); the in-memory one holds nothing."""
        ...


def ppma_only[T: (Event, Task)](item: T | None) -> T:
    """Return ``item`` if it is PPMA's own, else raise (the own-space rule, PPMA#411)."""
    if item is None:
        raise NotFound("The item no longer exists.")
    if not item.ppma:
        raise NotPpmaItem(f"Only items in the {PPMA_NAME} calendar or task list can be changed.")
    return item


FAKE_PPMA_LIST = ListInfo("fake-ppma-list", PPMA_NAME)
FAKE_PPMA_CALENDAR_ID = "fake-ppma-calendar"


class FakeStore:
    """In-memory Calendar and To Do for tests; the user's side is edited directly.

    Task writes search only the PPMA list, like the Graph store, which can address a task
    only through its list: a task elsewhere is ``NotFound`` to a write, never a silent edit.
    """

    def __init__(
        self,
        events: Iterable[Event] = (),
        tasks: Iterable[Task] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lists: Iterable[ListInfo] = (),
    ) -> None:
        self.event_items = {item.id: item for item in events}
        self.task_items = {item.id: item for item in tasks}
        self.lists = [FAKE_PPMA_LIST, *lists]
        self.clock = clock
        self._ids = count(1)
        self.commands: dict[str, str] = {}
        """Command id to the item it created, mirroring the Graph marker the real store stamps."""

    async def check(self, start: datetime, end: datetime) -> dict[str, object]:
        """The same report as the real store's, on the in-memory items (no Graph access)."""
        events = await self.events(start, end)
        return check_report(
            access="fake",
            calendars=len({e.calendar for e in self.event_items.values()} | {PPMA_NAME}),
            events=len(events),
            lists=self.lists,
            tasks=await self.tasks(start),
            ppma_calendar=True,
            ppma_list=True,
        )

    def _id(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    async def events(self, start: datetime, end: datetime) -> list[Event]:
        return [e for e in self.event_items.values() if e.end > start and e.start < end]

    async def event(self, item_id: str) -> Event | None:
        return self.event_items.get(item_id)

    async def tasks(self, completed_since: datetime) -> list[Task]:
        return [
            t
            for t in self.task_items.values()
            if not t.completed or (t.completed_at is not None and t.completed_at >= completed_since)
        ]

    async def task(self, item_id: str, list_id: str) -> Task | None:
        found = self.task_items.get(item_id)
        return found if found is not None and found.list_id == list_id else None

    def _ppma_task(self, item_id: str) -> Task:
        """A write addresses a task through the PPMA list only; elsewhere is as good as gone."""
        found = self.task_items.get(item_id)
        if found is None or found.list_id != FAKE_PPMA_LIST.id:
            raise NotFound("The item is not in PPMA's own task list.")
        return found

    async def add_event(
        self, title: str, start: datetime, end: datetime, location: str | None, command_id: str
    ) -> Event:
        item = Event(
            self._id("e"),
            title,
            start,
            end,
            False,
            PPMA_NAME,
            location,
            ppma=True,
            created_at=self.clock(),
            calendar_id=FAKE_PPMA_CALENDAR_ID,
        )
        self.event_items[item.id] = item
        self.commands[command_id] = item.id
        return item

    async def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        item = replace(ppma_only(await self.event(item_id)), start=start, end=end)
        self.event_items[item_id] = item
        return item

    async def remove_event(self, item_id: str) -> None:
        ppma_only(await self.event(item_id))
        del self.event_items[item_id]

    async def add_task(self, title: str, due: datetime | None, command_id: str) -> Task:
        item = Task(
            self._id("t"),
            title,
            PPMA_NAME,
            due,
            ppma=True,
            created_at=self.clock(),
            list_id=FAKE_PPMA_LIST.id,
        )
        self.task_items[item.id] = item
        self.commands[command_id] = item.id
        return item

    async def complete_task(self, item_id: str) -> Task:
        item = self._ppma_task(item_id)
        done = replace(item, completed=True, completed_at=self.clock())
        self.task_items[item_id] = done
        return done

    async def remove_task(self, item_id: str) -> None:
        self._ppma_task(item_id)
        del self.task_items[item_id]

    async def find_event_by_command(self, command_id: str) -> Event | None:
        return self.event_items.get(self.commands.get(command_id, ""))

    async def find_task_by_command(self, command_id: str) -> Task | None:
        return self.task_items.get(self.commands.get(command_id, ""))

    async def aclose(self) -> None:
        """The in-memory store holds nothing to release (``--fake`` still closes it)."""
