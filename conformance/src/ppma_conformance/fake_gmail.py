"""Offline Gmail REST server: full/history pagination, expiry and strictly read-only API."""

import base64
import copy
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

TOKEN = "offline-gmail-upstream-token"
# The fake's own "now", so `newer_than:` never depends on when a test runs.
NOW = datetime(2026, 10, 18, tzinfo=UTC)
CONTROL = "offline-gmail-control-key"
_TYPES = {
    "messagesAdded": "messageAdded",
    "messagesDeleted": "messageDeleted",
    "labelsAdded": "labelAdded",
    "labelsRemoved": "labelRemoved",
}
"""A history record's key → the ``historyTypes`` value that asks for it."""


class FakeGmail:
    """Usable through MockTransport or actual loopback HTTP, with no Google calls."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.history: list[tuple[int, dict[str, Any]]] = []
        self.sequence, self.minimum, self.page_size = 1, 1, page_size
        self.requests: list[tuple[str, str]] = []
        self.history_types: list[list[str]] = []
        self.unavailable: int | None = None
        self.message_failures: dict[str, int] = {}
        self.thread_failures: dict[str, int] = {}
        self.server: ThreadingHTTPServer | None = None
        self.worker: threading.Thread | None = None
        self.lock = threading.RLock()
        self.now = NOW

    def receive(
        self,
        identifier: str,
        subject: str,
        *,
        labels: list[str] | None = None,
        received_at: datetime | None = None,
        thread: str | None = None,
    ) -> None:
        received_at = received_at or self.now - timedelta(days=1)
        with self.lock:
            self.sequence += 1
            thread_id = thread or "thread-" + identifier
            self.records[identifier] = {
                "id": identifier,
                "threadId": thread_id,
                "internalDate": str(int(received_at.timestamp() * 1000)),
                "snippet": "Test mail snippet.",
                "labelIds": labels or ["INBOX", "UNREAD"],
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [
                        {"name": "Subject", "value": subject},
                        {"name": "From", "value": "test@example.invalid"},
                    ],
                    "body": {"data": base64.urlsafe_b64encode(b"Test mail body.").decode()},
                },
            }
            self.history.append(
                (
                    self.sequence,
                    {"messagesAdded": [{"message": {"id": identifier, "threadId": thread_id}}]},
                )
            )

    def archive(self, identifier: str) -> None:
        """Remove INBOX from a message, as archiving its thread does; report labelRemoved."""
        self.relabel(identifier, add=(), remove=("INBOX",))

    def read(self, identifier: str) -> None:
        """Remove UNREAD from a message, as reading it does; report labelRemoved."""
        self.relabel(identifier, add=(), remove=("UNREAD",))

    def trash(self, identifier: str) -> None:
        """Add TRASH and remove INBOX from a message; report labelAdded and labelRemoved."""
        self.relabel(identifier, add=("TRASH",), remove=("INBOX",))

    def delete(self, identifier: str) -> None:
        """Forget a message, as a trashed message's auto-purge does; report messageDeleted."""
        with self.lock:
            self.sequence += 1
            record = self.records.pop(identifier, None)
            thread_id = record["threadId"] if record else identifier
            self.history.append(
                (
                    self.sequence,
                    {"messagesDeleted": [{"message": {"id": identifier, "threadId": thread_id}}]},
                )
            )

    def relabel(
        self, identifier: str, *, add: tuple[str, ...] = (), remove: tuple[str, ...] = ()
    ) -> None:
        """Add and remove labels on a message; report labelAdded and labelRemoved."""
        with self.lock:
            record = self.records[identifier]
            for labels, key in ((add, "labelsAdded"), (remove, "labelsRemoved")):
                if not labels:
                    continue
                self.sequence += 1
                if key == "labelsAdded":
                    record["labelIds"] = list(dict.fromkeys([*record["labelIds"], *labels]))
                else:
                    record["labelIds"] = [
                        label for label in record["labelIds"] if label not in labels
                    ]
                self.history.append(
                    (
                        self.sequence,
                        {
                            key: [
                                {
                                    "message": {
                                        "id": identifier,
                                        "threadId": record["threadId"],
                                    },
                                    "labelIds": list(labels),
                                }
                            ]
                        },
                    )
                )

    def respond(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            if request.url.path.startswith("/_test/"):
                if request.headers.get("X-Test-Control-Key") != CONTROL:
                    return httpx.Response(403)
                if request.url.path == "/_test/receive" and request.method == "POST":
                    payload = json.loads(request.content)
                    self.receive(payload["id"], payload["subject"])
                    return httpx.Response(200, json={"received": True})
                if request.url.path == "/_test/state" and request.method == "GET":
                    return httpx.Response(
                        200,
                        json={"requests": self.requests, "messages": copy.deepcopy(self.records)},
                    )
                return httpx.Response(404)
            self.requests.append((request.method, request.url.path))
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                return httpx.Response(401)
            if request.method != "GET":
                return httpx.Response(405, json={"error": "read-only fake upstream"})
            if self.unavailable:
                return httpx.Response(self.unavailable)
            root = "/gmail/v1/users/me"
            if request.url.path == root + "/profile":
                return httpx.Response(200, json={"historyId": str(self.sequence)})
            params = request.url.params
            if request.url.path == root + "/history":
                start = int(params["startHistoryId"])
                if start < self.minimum:
                    return httpx.Response(404)
                types = params.get_list("historyTypes")
                self.history_types.append(types)
                # Like Gmail, a record lists only the change types the request asked for.
                records = [
                    {"id": str(seq), **body}
                    for seq, body in self.history
                    if seq > start and (not types or any(_TYPES[key] in types for key in body))
                ]
                return self._page(records, params, "history", historyId=str(self.sequence))
            if request.url.path == root + "/messages":
                matches = self._query(params.get("q", ""))
                if matches is None:
                    return httpx.Response(400, json={"error": "unsupported query"})
                return self._page(
                    [
                        {"id": identifier, "threadId": record["threadId"]}
                        for identifier, record in self.records.items()
                        if matches(record)
                    ],
                    params,
                    "messages",
                )
            if request.url.path.startswith(root + "/messages/"):
                identifier = request.url.path.removeprefix(root + "/messages/")
                if identifier in self.message_failures:
                    return httpx.Response(self.message_failures[identifier])
                if identifier in self.records:
                    return httpx.Response(200, json=copy.deepcopy(self.records[identifier]))
            if request.url.path.startswith(root + "/threads/"):
                return self._thread(request.url.path.removeprefix(root + "/threads/"), params)
            return httpx.Response(404)

    def _thread(self, identifier: str, params: httpx.QueryParams) -> httpx.Response:
        """``threads.get`` in ``minimal`` or ``metadata`` format: every message's labels, and
        with ``metadata`` the headers named by ``metadataHeaders``; 404 once no message is left."""
        if identifier in self.thread_failures:
            return httpx.Response(self.thread_failures[identifier])
        wanted = {name.lower() for name in params.get_list("metadataHeaders")}
        messages = []
        for record in self.records.values():
            if record["threadId"] != identifier:
                continue
            message = {
                key: copy.deepcopy(record[key])
                for key in ("id", "threadId", "labelIds", "internalDate", "snippet")
            }
            if params.get("format") == "metadata":
                headers = record["payload"]["headers"]
                message["payload"] = {
                    "headers": [h for h in headers if h["name"].lower() in wanted]
                }
            messages.append(message)
        if not messages:
            return httpx.Response(404)
        return httpx.Response(200, json={"id": identifier, "messages": messages})

    def _query(self, query: str) -> Any:
        """Only `-in:<label>` and `newer_than:<n>d`; anything else is refused, not ignored."""
        excluded: set[str] = set()
        since: datetime | None = None
        for term in query.split():
            if term.startswith("-in:"):
                excluded.add(term.removeprefix("-in:").upper())
            elif match := re.fullmatch(r"newer_than:(\d+)d", term):
                since = self.now - timedelta(days=int(match[1]))
            else:
                return None

        def matches(record: dict[str, Any]) -> bool:
            if excluded.intersection(record.get("labelIds", [])):
                return False
            received = datetime.fromtimestamp(int(record["internalDate"]) / 1000, UTC)
            # Gmail's newer_than:Nd includes mail received exactly N days ago.
            return since is None or received >= since

        return matches

    def _page(
        self, records: list[dict[str, Any]], params: httpx.QueryParams, key: str, **extra: Any
    ) -> httpx.Response:
        offset = int(params.get("pageToken", "0"))
        following = offset + self.page_size
        result = {key: records[offset:following], **extra}
        if following < len(records):
            result["nextPageToken"] = str(following)
        return httpx.Response(200, json=result)

    def start(self) -> str:
        """Random loopback socket, with no installed provider credentials."""
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._respond("GET")

            def do_POST(self) -> None:
                self._respond("POST")

            def _respond(self, method: str) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                answer = upstream.respond(
                    httpx.Request(
                        method,
                        "http://127.0.0.1" + self.path,
                        headers=dict(self.headers),
                        content=body,
                    )
                )
                self.send_response(answer.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        return f"http://127.0.0.1:{self.server.server_port}/gmail/v1"

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.worker:
            self.worker.join(timeout=5)
