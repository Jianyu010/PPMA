"""The real store over Microsoft Graph, against a fake Graph that speaks its JSON shapes."""

import json
import re
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from ppma_outlook.auth import Tokens
from ppma_outlook.graph import MARKER_ID, GraphError, GraphStore
from ppma_outlook.store import PPMA_NAME, NotFound, NotPpmaItem

H = timedelta(hours=1)
NOW = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


class FakeGraph:
    """Calendar and To Do as Graph serves them: windows, markers, and PPMA-space guards."""

    def __init__(self) -> None:
        self.calendars: dict[str, dict[str, Any]] = {"cal-home": {"id": "cal-home", "name": "Home"}}
        self.events: dict[str, list[dict[str, Any]]] = {"cal-home": []}
        self.lists: dict[str, dict[str, Any]] = {
            "list-home": {"id": "list-home", "displayName": "Tasks"}
        }
        self.tasks: dict[str, list[dict[str, Any]]] = {"list-home": []}
        self.requests: list[tuple[str, str]] = []
        self.ids = count(1)
        self.split_task_pages = False
        self.fail_status = 0
        """When nonzero, every request answers with this status (a Graph outage)."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail_status:
            return httpx.Response(self.fail_status, json={"error": {"message": "outage"}})
        method, url = request.method, urlparse(str(request.url))
        path = url.path.removeprefix("/v1.0")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = json.loads(request.content) if request.content else {}
        self.requests.append((method, path))
        try:
            return self._route(method, path, query, body)
        except LookupError:
            return httpx.Response(404, json={"error": {"message": "not found"}})

    def _route(
        self, method: str, path: str, query: dict[str, str], body: dict[str, Any]
    ) -> httpx.Response:
        if method == "GET" and path == "/me":
            return httpx.Response(200, json={"userPrincipalName": "user@example.com"})
        if path == "/me/calendars" and method == "GET":
            return httpx.Response(200, json={"value": list(self.calendars.values())})
        if path == "/me/calendars" and method == "POST":
            calendar = {"id": f"cal-{next(self.ids)}", "name": body["name"]}
            self.calendars[calendar["id"]] = calendar
            self.events[calendar["id"]] = []
            return httpx.Response(201, json=calendar)
        if match := re.fullmatch(r"/me/calendars/(.+)/calendarView", path):
            start = datetime.fromisoformat(query["startDateTime"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(query["endDateTime"].replace("Z", "+00:00"))
            items = [
                raw
                for raw in self.events[match[1]]
                if _dtz(raw["end"]) > start and _dtz(raw["start"]) < end
            ]
            return httpx.Response(200, json={"value": items})
        if match := re.fullmatch(r"/me/calendars/(.+)/events", path):
            if method == "POST":
                raw = {**body, "id": f"e{next(self.ids)}", "createdDateTime": NOW.isoformat()}
                self.events[match[1]].append(raw)
                return httpx.Response(201, json=raw)
            if method == "GET" and "$filter" in query:  # find by command marker
                found = query["$filter"].split("ep/Value eq '", 1)[1].rstrip("')")
                found = found.rstrip("'")
                hits = [raw for raw in self.events[match[1]] if _marker(raw) == found]
                return httpx.Response(200, json={"value": hits})
            raise LookupError(path)
        if match := re.fullmatch(r"/me/events/(.+)", path):
            if method == "GET":
                raw, calendar = self._event(match[1])
                return httpx.Response(200, json={**raw, "calendar": calendar})
            if method == "PATCH":
                raw, _ = self._event(match[1])
                raw.update(body)
                return httpx.Response(200, json=raw)
            if method == "DELETE":
                raw, _ = self._event(match[1])
                for items in self.events.values():
                    if raw in items:
                        items.remove(raw)
                return httpx.Response(204)
        if path == "/me/todo/lists" and method == "GET":
            return httpx.Response(200, json={"value": list(self.lists.values())})
        if path == "/me/todo/lists" and method == "POST":
            task_list = {"id": f"list-{next(self.ids)}", "displayName": body["displayName"]}
            self.lists[task_list["id"]] = task_list
            self.tasks[task_list["id"]] = []
            return httpx.Response(201, json=task_list)
        if match := re.fullmatch(r"/me/todo/lists/(.+)/tasks", path):
            if method == "POST":
                raw = {
                    **body,
                    "id": f"t{next(self.ids)}",
                    "status": "notStarted",
                    "createdDateTime": NOW.isoformat(),
                }
                self.tasks[match[1]].append(raw)
                return httpx.Response(201, json=raw)
            items = self.tasks[match[1]]
            if self.split_task_pages and len(items) > 1:
                self.split_task_pages = False  # once, then a plain second page
                next_url = f"https://graph.microsoft.com/v1.0{path}?page=2"
                return httpx.Response(200, json={"value": items[:1], "@odata.nextLink": next_url})
            if query.get("page") == "2":
                return httpx.Response(200, json={"value": items[1:]})
            return httpx.Response(200, json={"value": items})
        if match := re.fullmatch(r"/me/todo/lists/(.+)/tasks/(.+)", path):
            raw = self._task(match[1], match[2])
            if method == "GET":
                return httpx.Response(200, json=raw)
            if method == "PATCH":
                raw.update(body)
                if body.get("status") == "completed":
                    raw["completedDateTime"] = {
                        "dateTime": "2026-10-20T12:00:00",
                        "timeZone": "UTC",
                    }
                return httpx.Response(200, json=raw)
            if method == "DELETE":
                self.tasks[match[1]].remove(raw)
                return httpx.Response(204)
        raise LookupError(f"{method} {path}")

    def _event(self, item_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        for calendar_id, items in self.events.items():
            for raw in items:
                if raw["id"] == item_id:
                    return raw, self.calendars[calendar_id]
        raise LookupError(item_id)

    def _task(self, list_id: str, item_id: str) -> dict[str, Any]:
        for raw in self.tasks.get(list_id, []):
            if raw["id"] == item_id:
                return raw
        raise LookupError(item_id)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _dtz(value: dict[str, Any]) -> datetime:
    parsed = datetime.fromisoformat(str(value["dateTime"])[:19])
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _marker(raw: dict[str, Any]) -> str:
    for prop in raw.get("singleValueExtendedProperties", ()):
        if prop.get("id") == MARKER_ID:
            return str(prop["value"])
    return ""


class FixedTokens:
    """A token source that never refreshes; the fake Graph ignores the bearer anyway."""

    def __init__(self) -> None:
        self.tokens = Tokens("ACC", "REF", datetime.now(UTC) + timedelta(hours=1))

    async def token(self) -> str:
        return self.tokens.access


@pytest.fixture
def graph() -> FakeGraph:
    return FakeGraph()


def store(graph: FakeGraph) -> GraphStore:
    return GraphStore(FixedTokens(), transport=graph.transport())


def home_event(graph: FakeGraph, item_id: str = "he1") -> None:
    """The user's own event, in their Home calendar."""
    graph.events["cal-home"].append(
        {
            "id": item_id,
            "subject": "Dentist",
            "start": {"dateTime": "2026-10-20T10:00:00", "timeZone": "UTC"},
            "end": {"dateTime": "2026-10-20T11:00:00", "timeZone": "UTC"},
            "isAllDay": False,
            "location": {"displayName": "Clinic"},
            "createdDateTime": "2026-10-19T08:00:00",
        }
    )


def home_task(graph: FakeGraph, item_id: str = "ht1", *, completed: bool = False) -> None:
    """The user's own task, in their Tasks list."""
    graph.tasks["list-home"].append(
        {
            "id": item_id,
            "title": "Call mum",
            "status": "completed" if completed else "notStarted",
            "completedDateTime": {"dateTime": "2026-10-20T08:00:00", "timeZone": "UTC"}
            if completed
            else None,
            "createdDateTime": "2026-10-19T08:00:00",
        }
    )


@pytest.mark.anyio
async def test_the_ppma_calendar_and_list_are_created_once(graph: FakeGraph) -> None:
    the_store = store(graph)
    await the_store.add_event("Focus", NOW, NOW + H, None, "CMD-1")
    await the_store.add_task("Call mum", None, "CMD-2")
    await the_store.add_event("Focus more", NOW + H, NOW + 2 * H, None, "CMD-3")
    creations = [
        r for r in graph.requests if r[0] == "POST" and r[1] in ("/me/calendars", "/me/todo/lists")
    ]
    assert len(creations) == 2  # one calendar, one list — not one per write
    await the_store.aclose()


@pytest.mark.anyio
async def test_events_read_every_calendar_in_the_window(graph: FakeGraph) -> None:
    home_event(graph)
    the_store = store(graph)
    ppma = await the_store.add_event("Focus", NOW, NOW + H, None, "CMD")
    result = await the_store.events(NOW - H, NOW + 2 * H)
    assert {e.id for e in result} == {"he1", ppma.id}
    assert [e.calendar for e in result if e.id == "he1"] == ["Home"]
    outside = await the_store.events(NOW + 3 * H, NOW + 4 * H)
    assert outside == []
    await the_store.aclose()


@pytest.mark.anyio
async def test_a_created_event_carries_its_command_marker(graph: FakeGraph) -> None:
    the_store = store(graph)
    created = await the_store.add_event("Focus", NOW, NOW + H, "Desk", "CMD-9")
    assert created.ppma
    assert created.calendar == PPMA_NAME
    assert await the_store.find_event_by_command("CMD-9") == created
    assert await the_store.find_event_by_command("CMD-OTHER") is None
    await the_store.aclose()


@pytest.mark.anyio
async def test_event_reads_the_parent_calendar(graph: FakeGraph) -> None:
    home_event(graph)
    the_store = store(graph)
    found = await the_store.event("he1")
    assert found is not None
    assert (found.calendar, found.calendar_id, found.ppma) == ("Home", "cal-home", False)
    assert await the_store.event("missing") is None  # a 404 is an absent item, not an error
    await the_store.aclose()


@pytest.mark.anyio
async def test_move_and_remove_guard_the_ppma_space(graph: FakeGraph) -> None:
    home_event(graph)
    the_store = store(graph)
    with pytest.raises(NotPpmaItem):
        await the_store.move_event("he1", NOW, NOW + H)
    with pytest.raises(NotFound):
        await the_store.move_event("gone", NOW, NOW + H)
    with pytest.raises(NotPpmaItem):
        await the_store.remove_event("he1")
    created = await the_store.add_event("Focus", NOW, NOW + H, None, "CMD")
    moved = await the_store.move_event(created.id, NOW + H, NOW + 2 * H)
    assert (moved.start, moved.end) == (NOW + H, NOW + 2 * H)
    await the_store.remove_event(created.id)
    assert await the_store.event(created.id) is None
    await the_store.aclose()


@pytest.mark.anyio
async def test_tasks_read_every_list_and_follow_next_links(graph: FakeGraph) -> None:
    home_task(graph, "ht1")
    graph.split_task_pages = True
    home_task(graph, "ht2", completed=True)
    the_store = store(graph)
    mine = await the_store.add_task("Call dad", None, "CMD")
    result = await the_store.tasks(NOW - H)
    assert {t.id for t in result} == {"ht1", "ht2", mine.id}
    late = await the_store.tasks(NOW + H)  # the completed one is older news than that
    assert {t.id for t in late} == {"ht1", mine.id}
    await the_store.aclose()


@pytest.mark.anyio
async def test_a_created_task_carries_its_command_extension(graph: FakeGraph) -> None:
    the_store = store(graph)
    created = await the_store.add_task("Call dad", NOW, "CMD-9")
    assert created.ppma
    assert created.list == PPMA_NAME
    assert await the_store.find_task_by_command("CMD-9") == created
    assert await the_store.find_task_by_command("CMD-OTHER") is None
    await the_store.aclose()


@pytest.mark.anyio
async def test_task_writes_stay_in_the_ppma_list(graph: FakeGraph) -> None:
    home_task(graph)
    the_store = store(graph)
    with pytest.raises(NotFound):
        await the_store.complete_task("ht1")
    with pytest.raises(NotFound):
        await the_store.remove_task("ht1")
    created = await the_store.add_task("Call dad", None, "CMD")
    done = await the_store.complete_task(created.id)
    assert done.completed
    assert done.completed_at is not None
    await the_store.remove_task(created.id)
    assert await the_store.task(created.id, "any-list") is None
    await the_store.aclose()


@pytest.mark.anyio
async def test_check_reports_the_account_and_counts_without_creating_anything(
    graph: FakeGraph,
) -> None:
    home_event(graph)
    home_task(graph)
    the_store = store(graph)
    bare = await the_store.check(NOW - H, NOW + 2 * H)
    assert bare["calendars"] == 1
    assert bare["ppma_calendar_exists"] is False
    assert bare["task_lists"] == 1
    assert bare["ppma_list_exists"] is False
    await the_store.add_event("Focus", NOW, NOW + H, None, "CMD")  # makes the PPMA space
    await the_store.add_task("Call dad", None, "CMD-2")
    report = await the_store.check(NOW - H, NOW + 2 * H)
    assert report["access"] == "user@example.com"
    assert report["calendars"] == 2
    assert report["events_in_window"] == 2
    assert report["task_lists"] == 2
    assert report["open_tasks"] == 2
    assert report["completed_tasks_since_start"] == 0
    assert report["ppma_calendar_exists"] is True
    assert report["ppma_list_exists"] is True
    await the_store.aclose()


@pytest.mark.anyio
async def test_a_graph_failure_is_a_safe_error(graph: FakeGraph) -> None:
    the_store = store(graph)
    graph.fail_status = 503
    with pytest.raises(GraphError, match="Graph refused"):
        await the_store.tasks(NOW - H)
    await the_store.aclose()


@pytest.mark.anyio
async def test_a_write_returns_exactly_what_a_later_read_returns(graph: FakeGraph) -> None:
    """Graph stores whole seconds: sub-second command times round-trip as the second they
    truncate to, so the next poll sees no spurious change of PPMA's own item."""
    the_store = store(graph)
    half = timedelta(microseconds=500_000)
    created = await the_store.add_event("Focus", NOW + half, NOW + H + half, None, "CMD")
    assert (created.start, created.end) == (NOW, NOW + H)
    assert await the_store.event(created.id) == created
    task = await the_store.add_task("Call dad", NOW + half, "CMD-2")
    assert task.due == NOW
    assert await the_store.find_task_by_command("CMD-2") == task
    await the_store.aclose()


@pytest.mark.anyio
async def test_refused_task_writes_never_create_the_ppma_list(graph: FakeGraph) -> None:
    home_task(graph)
    the_store = store(graph)
    with pytest.raises(NotFound):
        await the_store.complete_task("ht1")
    with pytest.raises(NotFound):
        await the_store.remove_task("ht1")
    assert all(raw["displayName"] != PPMA_NAME for raw in graph.lists.values())
    await the_store.add_task("Call dad", None, "CMD")  # a create is what makes the list
    assert any(raw["displayName"] == PPMA_NAME for raw in graph.lists.values())
    await the_store.aclose()


@pytest.mark.anyio
async def test_graph_timestamps_with_seven_fractional_zeros_are_parsed(graph: FakeGraph) -> None:
    graph.events["cal-home"].append(
        {
            "id": "he7",
            "subject": "Dentist",
            "start": {"dateTime": "2026-10-20T10:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": "2026-10-20T11:00:00.0000000", "timeZone": "UTC"},
            "isAllDay": False,
            "createdDateTime": "2026-10-19T08:00:00.0000000Z",
        }
    )
    the_store = store(graph)
    found = await the_store.event("he7")
    assert found is not None
    assert found.created_at == datetime(2026, 10, 19, 8, 0, tzinfo=UTC)
    assert (found.start, found.end) == (NOW + H, NOW + 2 * H)
    await the_store.aclose()
