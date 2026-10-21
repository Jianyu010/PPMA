"""The real store: Outlook Calendar and Microsoft To Do through Microsoft Graph.

Graph assigns ids, so a create cannot know its item's id up front: every created item carries
a marker naming the command that made it — events a single-value extended property
(:data:`MARKER_ID`), tasks an open extension (:data:`TASK_EXTENSION`) — and reconcile finds
the item by that marker (PPMA#411). Reads go wide (every calendar's ``calendarView``, every
task list), writes only ever address PPMA's own calendar and list, which are found by name and
created on first write. Every call is one bounded request; listings follow
``@odata.nextLink`` up to :data:`PAGE_LIMIT` pages. Times are whole UTC seconds — Graph's
``dateTime`` carries no fraction — so a write returns exactly what a later read yields.
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

import httpx

from ppma_outlook.store import (
    PPMA_NAME,
    Event,
    ListInfo,
    NotFound,
    Task,
    check_report,
    ppma_only,
)

logger = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
MARKER_GUID = "5da3ba51-4f47-4a29-9dc8-90a06e5f2f77"
MARKER_ID = f"String {{{MARKER_GUID}}} Name ppmaCommand"
"""The extended property that names, on a created event, the command that created it."""
TASK_EXTENSION = "ppma.command"
"""The open extension that names, on a created task, the command that created it."""
HTTP_TIMEOUT = 20.0
PAGE_LIMIT = 10
"""Pages followed per listing; past this the answer is treated as refused, not paged forever."""


class GraphError(Exception):
    """Graph refused or failed; the message is safe to show (no token text, no raw body)."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _utc_seconds(value: datetime) -> datetime:
    """The instant as Graph holds it: UTC, whole seconds — its ``dateTime`` format has none."""
    return value.astimezone(UTC).replace(microsecond=0)


def _zone(value: datetime) -> dict[str, str]:
    """A datetime as Graph expects it: UTC, no offset inside the string."""
    moment = _utc_seconds(value)
    return {"dateTime": moment.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}


def _graph_time(text: str) -> datetime | None:
    """A Graph timestamp as a UTC datetime: whole seconds, because Graph writes seven
    fractional zeros that ``datetime.fromisoformat`` refuses."""
    try:
        parsed = datetime.fromisoformat(text[:19])
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _dtz(value: Any) -> datetime | None:
    """A Graph ``dateTimeTimeZone`` as a UTC datetime; Graph serves UTC unless asked otherwise."""
    if not isinstance(value, dict) or not value.get("dateTime"):
        return None
    return _graph_time(str(value["dateTime"]))


def _iso(value: Any) -> datetime | None:
    """A plain Graph timestamp string (``createdDateTime``) as a UTC datetime."""
    if not value:
        return None
    return _graph_time(str(value))


def _text(value: Any) -> str | None:
    return None if not value else str(value)


class BearerSource(Protocol):
    """What the store needs from auth: a valid bearer token, fetched per request."""

    async def token(self) -> str: ...


class GraphStore:
    """The :class:`~ppma_outlook.store.Store` protocol over Microsoft Graph."""

    def __init__(self, tokens: BearerSource, *, transport: httpx.AsyncBaseTransport | None = None):
        self._tokens = tokens
        self._http = httpx.AsyncClient(base_url=GRAPH, timeout=HTTP_TIMEOUT, transport=transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        expect: tuple[int, ...],
    ) -> dict[str, Any] | None:
        """One request; the parsed answer, ``None`` for an empty body, :class:`GraphError` else."""
        headers = {"Authorization": f"Bearer {await self._tokens.token()}"}
        try:
            response = await self._http.request(
                method, path, params=params, json=body, headers=headers
            )
        except httpx.HTTPError as exc:
            raise GraphError(f"Graph is unreachable ({type(exc).__name__}).") from exc
        if response.status_code not in expect:
            raise GraphError(
                f"Graph refused {method} {path.split('?')[0]} ({response.status_code}).",
                status=response.status_code,
            )
        return response.json() if response.content else None

    async def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        """A GET whose 404 means the item is gone, not an error."""
        try:
            return await self._call("GET", path, params=params, expect=(200,))
        except GraphError as exc:
            if exc.status == 404:
                return None
            raise

    async def _collect(
        self, path: str, params: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """Every page of a listing: Graph pages large answer sets via ``@odata.nextLink``."""
        items: list[dict[str, Any]] = []
        for _ in range(PAGE_LIMIT):
            page = await self._call("GET", path, params=params, expect=(200,))
            items.extend((page or {}).get("value", []))
            next_link = str((page or {}).get("@odata.nextLink") or "")
            if not next_link:
                return items
            url = urlparse(next_link)
            path = url.path.removeprefix("/v1.0")
            params = {key: value[0] for key, value in parse_qs(url.query).items()}
        raise GraphError("Graph kept paging past the connector's page limit.")

    async def _calendars(self) -> list[dict[str, Any]]:
        return await self._collect("/me/calendars")

    async def _known_calendar(self) -> str | None:
        """The PPMA calendar's id if one exists; a read never creates it."""
        for raw in await self._calendars():
            if raw.get("name") == PPMA_NAME:
                return str(raw["id"])
        return None

    async def _ppma_calendar(self) -> str:
        """The PPMA calendar's id, creating the calendar on the first write to it."""
        known = await self._known_calendar()
        if known is not None:
            return known
        raw = await self._call("POST", "/me/calendars", body={"name": PPMA_NAME}, expect=(201,))
        return str((raw or {}).get("id", ""))

    async def _lists(self) -> list[ListInfo]:
        return [
            ListInfo(str(raw["id"]), str(raw.get("displayName", "")))
            for raw in await self._collect("/me/todo/lists")
        ]

    async def _known_list(self) -> str | None:
        """The PPMA task list's id if one exists; a read never creates it."""
        for info in await self._lists():
            if info.title == PPMA_NAME:
                return info.id
        return None

    async def _ppma_list(self) -> str:
        """The PPMA task list's id, creating the list on the first write to it."""
        known = await self._known_list()
        if known is not None:
            return known
        raw = await self._call(
            "POST", "/me/todo/lists", body={"displayName": PPMA_NAME}, expect=(201,)
        )
        return str((raw or {}).get("id", ""))

    def _event(
        self, raw: dict[str, Any], *, calendar: str, calendar_id: str, ppma_id: str | None
    ) -> Event:
        """One Graph event as the connector's :class:`Event` (metadata only)."""
        return Event(
            id=str(raw.get("id", "")),
            title=str(raw.get("subject", "")),
            start=_dtz(raw.get("start")) or datetime(1970, 1, 1, tzinfo=UTC),
            end=_dtz(raw.get("end")) or datetime(1970, 1, 1, tzinfo=UTC),
            all_day=bool(raw.get("isAllDay", False)),
            calendar=calendar,
            location=_text((raw.get("location") or {}).get("displayName")),
            ppma=ppma_id is not None and calendar_id == ppma_id,
            created_at=_iso(raw.get("createdDateTime")),
            calendar_id=calendar_id,
        )

    def _task(self, raw: dict[str, Any], info: ListInfo, ppma_list_id: str | None) -> Task:
        """One Graph task as the connector's :class:`Task` (metadata only)."""
        return Task(
            id=str(raw.get("id", "")),
            title=str(raw.get("title", "")),
            list=info.title,
            due=_dtz(raw.get("dueDateTime")),
            completed=str(raw.get("status", "")) == "completed",
            completed_at=_dtz(raw.get("completedDateTime")),
            ppma=ppma_list_id is not None and info.id == ppma_list_id,
            created_at=_iso(raw.get("createdDateTime")),
            list_id=info.id,
        )

    async def _window(
        self, calendars: list[dict[str, Any]], start: datetime, end: datetime
    ) -> list[Event]:
        """Every event of every calendar that overlaps the window, each calendar one call."""
        ppma_id = await self._known_calendar()
        found: list[Event] = []
        for raw in calendars:
            calendar_id = str(raw["id"])
            items = await self._collect(
                f"/me/calendars/{calendar_id}/calendarView",
                {"startDateTime": start.isoformat(), "endDateTime": end.isoformat()},
            )
            found.extend(
                self._event(
                    item,
                    calendar=str(raw.get("name", "")),
                    calendar_id=calendar_id,
                    ppma_id=ppma_id,
                )
                for item in items
            )
        return found

    async def _list_tasks(self, info: ListInfo, ppma_list_id: str | None) -> list[Task]:
        items = await self._collect(f"/me/todo/lists/{info.id}/tasks")
        return [self._task(raw, info, ppma_list_id) for raw in items]

    async def _ppma_list_task(self, item_id: str, list_id: str) -> Task:
        """A write addresses a task through the PPMA list only; elsewhere is as good as gone."""
        raw = await self._get(f"/me/todo/lists/{list_id}/tasks/{item_id}")
        if raw is None:
            raise NotFound("The task is not in PPMA's own task list.")
        return self._task(raw, ListInfo(list_id, PPMA_NAME), list_id)

    async def events(self, start: datetime, end: datetime) -> list[Event]:
        return await self._window(await self._calendars(), start, end)

    async def event(self, item_id: str) -> Event | None:
        raw = await self._get(
            f"/me/events/{item_id}", params={"$expand": "calendar($select=id,name)"}
        )
        if raw is None:
            return None
        calendar = raw.get("calendar") or {}
        return self._event(
            raw,
            calendar=str(calendar.get("name", "")),
            calendar_id=str(calendar.get("id", "")),
            ppma_id=await self._known_calendar(),
        )

    async def tasks(self, completed_since: datetime) -> list[Task]:
        ppma_list_id = await self._known_list()
        found: list[Task] = []
        for info in await self._lists():
            for task in await self._list_tasks(info, ppma_list_id):
                if not task.completed or (
                    task.completed_at is not None and task.completed_at >= completed_since
                ):
                    found.append(task)
        return found

    async def task(self, item_id: str, list_id: str) -> Task | None:
        info = next((found for found in await self._lists() if found.id == list_id), None)
        if info is None:
            return None
        raw = await self._get(f"/me/todo/lists/{list_id}/tasks/{item_id}")
        return None if raw is None else self._task(raw, info, await self._known_list())

    async def add_event(
        self, title: str, start: datetime, end: datetime, location: str | None, command_id: str
    ) -> Event:
        calendar_id = await self._ppma_calendar()
        start, end = _utc_seconds(start), _utc_seconds(end)
        body: dict[str, Any] = {
            "subject": title,
            "start": _zone(start),
            "end": _zone(end),
            "singleValueExtendedProperties": [{"id": MARKER_ID, "value": command_id}],
        }
        if location:
            body["location"] = {"displayName": location}
        raw = await self._call(
            "POST", f"/me/calendars/{calendar_id}/events", body=body, expect=(201,)
        )
        if not raw or "id" not in raw:
            raise GraphError("Graph created the event but the answer was unreadable.")
        return Event(
            id=str(raw["id"]),
            title=title,
            start=start,
            end=end,
            all_day=False,
            calendar=PPMA_NAME,
            location=location,
            ppma=True,
            created_at=_iso(raw.get("createdDateTime")),
            calendar_id=calendar_id,
        )

    async def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        found = ppma_only(await self.event(item_id))
        start, end = _utc_seconds(start), _utc_seconds(end)
        raw = await self._call(
            "PATCH",
            f"/me/events/{item_id}",
            body={"start": _zone(start), "end": _zone(end)},
            expect=(200,),
        )
        if raw is None:
            raise NotFound("The event no longer exists.")
        return replace(found, start=start, end=end)

    async def remove_event(self, item_id: str) -> None:
        ppma_only(await self.event(item_id))
        try:
            await self._call("DELETE", f"/me/events/{item_id}", expect=(204,))
        except GraphError as exc:
            if exc.status == 404:
                raise NotFound("The event no longer exists.") from exc
            raise

    async def add_task(self, title: str, due: datetime | None, command_id: str) -> Task:
        list_id = await self._ppma_list()
        body: dict[str, Any] = {
            "title": title,
            "extensions": [
                {
                    "@odata.type": "microsoft.graph.openTypeExtension",
                    "extensionName": TASK_EXTENSION,
                    "command": command_id,
                }
            ],
        }
        if due is not None:
            due = _utc_seconds(due)
            body["dueDateTime"] = _zone(due)
        raw = await self._call("POST", f"/me/todo/lists/{list_id}/tasks", body=body, expect=(201,))
        if not raw or "id" not in raw:
            raise GraphError("Graph created the task but the answer was unreadable.")
        return Task(
            id=str(raw["id"]),
            title=title,
            list=PPMA_NAME,
            due=due,
            ppma=True,
            created_at=_iso(raw.get("createdDateTime")),
            list_id=list_id,
        )

    async def _existing_list(self) -> str:
        """The PPMA task list's id for a write that must not create it: a refused complete
        or remove leaves nothing behind, so the list appears only when there is a task to
        add to it."""
        list_id = await self._known_list()
        if list_id is None:
            raise NotFound("The task is not in PPMA's own task list.")
        return list_id

    async def complete_task(self, item_id: str) -> Task:
        list_id = await self._existing_list()
        found = await self._ppma_list_task(item_id, list_id)
        raw = await self._call(
            "PATCH",
            f"/me/todo/lists/{list_id}/tasks/{item_id}",
            body={"status": "completed"},
            expect=(200,),
        )
        done = self._task(raw or {}, ListInfo(list_id, PPMA_NAME), list_id)
        return replace(done, title=found.title, due=found.due)

    async def remove_task(self, item_id: str) -> None:
        list_id = await self._existing_list()
        await self._ppma_list_task(item_id, list_id)
        try:
            await self._call("DELETE", f"/me/todo/lists/{list_id}/tasks/{item_id}", expect=(204,))
        except GraphError as exc:
            if exc.status == 404:
                raise NotFound("The task is not in PPMA's own task list.") from exc
            raise

    async def find_event_by_command(self, command_id: str) -> Event | None:
        """The event a command created, by its marker; the marker makes a server id findable."""
        calendar_id = await self._known_calendar()
        if calendar_id is None:
            return None
        marker_filter = (
            f"SingleValueExtendedProperties/Any("
            f"ep: ep/Id eq '{MARKER_ID}' and ep/Value eq '{command_id}')"
        )
        hits = await self._collect(
            f"/me/calendars/{calendar_id}/events", {"$filter": marker_filter}
        )
        if not hits:
            return None
        return self._event(
            hits[0], calendar=PPMA_NAME, calendar_id=calendar_id, ppma_id=calendar_id
        )

    async def find_task_by_command(self, command_id: str) -> Task | None:
        """The task a command created, by its extension: tasks cannot be filtered by one."""
        list_id = await self._known_list()
        if list_id is None:
            return None
        info = ListInfo(list_id, PPMA_NAME)
        for raw in await self._collect(
            f"/me/todo/lists/{list_id}/tasks", {"$expand": "extensions"}
        ):
            for extension in raw.get("extensions", ()):
                names = (str(extension.get("id", "")), str(extension.get("extensionName", "")))
                if (
                    any(name.endswith(TASK_EXTENSION) for name in names)
                    and str(extension.get("command", "")) == command_id
                ):
                    return self._task(raw, info, list_id)
        return None

    async def check(self, start: datetime, end: datetime) -> dict[str, object]:
        """The ``ppma-outlook --check`` report: what the signed-in account can see, counts only."""
        me = await self._call("GET", "/me", expect=(200,)) or {}
        calendars = await self._calendars()
        window = await self._window(calendars, start, end)
        lists = await self._lists()
        ppma_list_id = next((info.id for info in lists if info.title == PPMA_NAME), None)
        tasks: list[Task] = []
        for info in lists:
            tasks.extend(
                task
                for task in await self._list_tasks(info, ppma_list_id)
                if not task.completed
                or (task.completed_at is not None and task.completed_at >= start)
            )
        return check_report(
            access=str(me.get("userPrincipalName", "")),
            calendars=len(calendars),
            events=len(window),
            lists=lists,
            tasks=tasks,
            ppma_calendar=any(raw.get("name") == PPMA_NAME for raw in calendars),
            ppma_list=ppma_list_id is not None,
        )
