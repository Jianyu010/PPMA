"""Offline Calendar REST upstream: cursors, pagination, idempotent inserts and edits."""

import asyncio
import copy
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

FAKE_TOKEN = "offline-calendar-upstream-token"


def _instant(value: Any) -> datetime | None:
    """An offset-aware instant from a free/busy range field, or ``None`` when unreadable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _edge(value: Any) -> datetime | None:
    """A record's time field: ``dateTime``, or an all-day ``date`` read as that UTC midnight."""
    if not isinstance(value, dict):
        return None
    if (instant := _instant(value.get("dateTime"))) is not None:
        return instant
    day = value.get("date")
    if not isinstance(day, str):
        return None
    try:
        return datetime.fromisoformat(day).replace(tzinfo=UTC)
    except ValueError:
        return None


FAKE_CONTROL = "offline-calendar-control-key"
FAKE_WEBHOOK = "offline-calendar-webhook-key"


class FakeCalendar:
    """Usable as httpx.MockTransport or as a standalone loopback HTTP server."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.history: list[tuple[int, dict[str, Any]]] = []
        self.page_size = page_size
        self.sequence = 0
        self.inserts: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.drop_insert_response = False
        self.crash_after_insert = False
        self.drop_update_response = False
        self.crash_after_update = False
        self.unavailable: int | None = None
        self.freebusy_extra: dict[str, dict[str, Any]] = {}
        """Extra calendars an answer names, to prove only the selected one may appear."""
        self.freebusy_errors: list[dict[str, Any]] = []
        """An error entry for the selected calendar: unknown availability, never free time."""
        self.server: ThreadingHTTPServer | None = None
        self.worker: threading.Thread | None = None
        self.restart_bridge: Callable[[], None] | None = None
        self._lock = threading.RLock()

    def edit(self, identifier: str, **changes: Any) -> dict[str, Any]:
        """An upstream user's edit gets a new revision even when private PPMA tags remain."""
        self.sequence += 1
        record = {
            **self.records.get(identifier, {}),
            **changes,
            "id": identifier,
            "etag": f'"v{self.sequence}"',
            "updated": (
                datetime(2026, 10, 17, tzinfo=UTC) + timedelta(seconds=self.sequence)
            ).isoformat(),
        }
        self.records[identifier] = record
        self.history.append((self.sequence, copy.deepcopy(record)))
        return copy.deepcopy(record)

    def respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/_test/"):
            if request.headers.get("X-Test-Control-Key") != FAKE_CONTROL:
                return httpx.Response(403)
            if request.url.path == "/_test/state":
                with self._lock:
                    return httpx.Response(
                        200,
                        json={"events": copy.deepcopy(self.records), "inserts": list(self.inserts)},
                    )
            if request.url.path == "/_test/edit" and request.method == "POST":
                data = json.loads(request.content)
                identifier = data.pop("id")
                with self._lock:
                    return httpx.Response(200, json=self.edit(identifier, **data))
            if (
                request.url.path == "/_test/restart-bridge"
                and request.method == "POST"
                and self.restart_bridge
            ):
                self.restart_bridge()
                return httpx.Response(200, json={"restarted": True})
            return httpx.Response(404)
        with self._lock:
            return self._respond(request)

    def _freebusy(self, request: httpx.Request) -> httpx.Response:
        """One calendar's busy intervals: observed events, never an inferred free answer."""
        body = json.loads(request.content)
        start = _instant(body.get("timeMin"))
        end = _instant(body.get("timeMax"))
        if start is None or end is None or end <= start:
            return httpx.Response(400, json={"error": "invalid free/busy range"})
        calendars: dict[str, Any] = {}
        for item in body.get("items", []):
            identifier = item.get("id") if isinstance(item, dict) else None
            if identifier != "primary":
                calendars[str(identifier)] = {"errors": [{"reason": "notFound"}]}
                continue
            busy = [
                {"start": window["start"].isoformat(), "end": window["end"].isoformat()}
                for window in self._busy(start, end)
            ]
            entry: dict[str, Any] = {"busy": busy}
            if self.freebusy_errors:
                entry["errors"] = list(self.freebusy_errors)
            calendars[identifier] = entry
        calendars.update(copy.deepcopy(self.freebusy_extra))
        return httpx.Response(
            200,
            json={
                "kind": "calendar#freeBusy",
                "timeMin": body.get("timeMin"),
                "timeMax": body.get("timeMax"),
                "calendars": calendars,
            },
        )

    def _busy(self, start: datetime, end: datetime) -> list[dict[str, datetime]]:
        """The fake's own events clipped to the range, cancelled and transparent ones excluded."""
        windows: list[dict[str, datetime]] = []
        for record in self.records.values():
            if record.get("status") == "cancelled" or record.get("transparency") == "transparent":
                continue
            beginning = _edge(record.get("start"))
            finish = _edge(record.get("end"))
            if beginning is None or finish is None:
                continue
            opening, closing = max(beginning, start), min(finish, end)
            if closing > opening:
                windows.append({"start": opening, "end": closing})
        return sorted(windows, key=lambda window: window["start"])

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.headers.get("Authorization") != f"Bearer {FAKE_TOKEN}":
            return httpx.Response(401, json={"error": "invalid test token"})
        if self.unavailable is not None:
            return httpx.Response(self.unavailable, json={"error": "offline fault"})
        path = request.url.path
        if path == "/calendar/v3/freeBusy" and request.method == "POST":
            return self._freebusy(request)
        root = "/calendar/v3/calendars/primary/events"
        if path == root and request.method == "POST":
            data = json.loads(request.content)
            identifier = data["id"]
            if identifier in self.records:
                return httpx.Response(409, json={"error": "duplicate id"})
            self.inserts.append(identifier)
            record = self.edit(identifier, **{k: v for k, v in data.items() if k != "id"})
            if self.crash_after_insert:
                self.crash_after_insert = False
                raise asyncio.CancelledError
            if self.drop_insert_response:
                self.drop_insert_response = False
                return httpx.Response(503, json={"error": "response lost after insert"})
            return httpx.Response(200, json=record)
        if request.method == "GET" and path.startswith(root + "/"):
            found = self.records.get(path.removeprefix(root + "/"))
            return httpx.Response(200 if found else 404, json=found or {"error": "not found"})
        if request.method == "PATCH" and path.startswith(root + "/"):
            # A patch names the fields that change; the event's other fields and private tags stay.
            identifier = path.removeprefix(root + "/")
            if identifier not in self.records:
                return httpx.Response(404, json={"error": "not found"})
            conditional = request.headers.get("If-Match")
            if conditional is not None and conditional != self.records[identifier].get("etag"):
                # Google refuses a conditional write whose etag is stale: someone else changed it.
                return httpx.Response(412, json={"error": "precondition failed"})
            record = self.edit(identifier, **json.loads(request.content))
            if self.crash_after_update:
                self.crash_after_update = False
                raise asyncio.CancelledError
            if self.drop_update_response:
                self.drop_update_response = False
                return httpx.Response(503, json={"error": "response lost after update"})
            return httpx.Response(200, json=record)
        if path != root or request.method != "GET":
            return httpx.Response(404, json={"error": "unsupported fake route"})
        query = request.url.params
        cursor = query.get("syncToken")
        if cursor is not None and (not cursor.startswith("c") or not cursor[1:].isdigit()):
            return httpx.Response(410, json={"error": "expired cursor"})
        start, offset, upper = int(cursor[1:]) if cursor else 0, 0, self.sequence
        page = query.get("pageToken")
        if page:
            start, offset, upper = map(int, page.split(":"))
        items = (
            [record for version, record in self.history if start < version <= upper]
            if cursor
            else [self.records[key] for key in sorted(self.records)]
        )
        selected = copy.deepcopy(items[offset : offset + self.page_size])
        answer: dict[str, Any] = {"items": selected}
        if offset + self.page_size < len(items):
            answer["nextPageToken"] = f"{start}:{offset + self.page_size}:{upper}"
        else:
            answer["nextSyncToken"] = f"c{upper}"
        return httpx.Response(200, json=answer)

    def start(self) -> str:
        """Bind a random loopback port; no outside service or credential is used."""
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._respond("GET")

            def do_POST(self) -> None:
                self._respond("POST")

            def do_PATCH(self) -> None:
                self._respond("PATCH")

            def _respond(self, method: str) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                reply = upstream.respond(
                    httpx.Request(
                        method,
                        f"http://127.0.0.1{self.path}",
                        headers=dict(self.headers),
                        content=body,
                    )
                )
                self.send_response(reply.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply.content)))
                self.end_headers()
                self.wfile.write(reply.content)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        return f"http://127.0.0.1:{self.server.server_port}/calendar/v3"

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.worker is not None:
            self.worker.join(timeout=5)
