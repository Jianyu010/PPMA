"""Shared plumbing for API tests: a fake-backed app plus a streaming ASGI test client.

httpx's ``ASGITransport`` buffers a streaming response, so it cannot read ``/stream`` or
``/converse`` incrementally. This module drives the FastAPI app directly over a minimal ASGI
``receive``/``send`` pair instead: one ``send`` becomes one yielded chunk, which is what makes the
SSE walkthrough and the heartbeat tests possible without a real socket.
"""

import asyncio
import json
import socket
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import uvicorn
from pydantic import BaseModel

from ppma.api.app import create_app
from ppma.api.auth import Authenticator, DevTokenAuth
from ppma.core.facade import EpistemicCore
from ppma.core.views import Views
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_conformance.sse import SseEvent, parse_sse
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest
from tests.runtime import helpers as runtime_helpers

AUTH = {"authorization": "Bearer dev"}
JSON_HEADERS = {"content-type": "application/json"}


@dataclass
class AppBuilt:
    """A fake-backed FastAPI app plus handles on its stores for assertions."""

    app: Any
    runtime: Runtime
    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    views: Views


@dataclass
class Response:
    """A complete, non-streamed ASGI response."""

    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes

    def header(self, name: str) -> str | None:
        """Return the (case-insensitive) decoded value of ``name``, or ``None``."""
        for key, value in self.headers:
            if key.decode("latin-1").lower() == name.lower():
                return value.decode("latin-1")
        return None

    def json(self) -> Any:
        """Parse the body as JSON."""
        return json.loads(self.body)


def build_app(
    root: Path, *, heartbeat_interval: float = 0.05, auth: Authenticator | None = None
) -> AppBuilt:
    """Wire the real Core + Runtime over in-memory stores and wrap them in the API (dev auth)."""
    built = runtime_helpers.build_runtime(root)
    app = create_app(
        built.runtime,
        built.views,
        built.core,
        auth=auth or DevTokenAuth(),
        heartbeat_interval=heartbeat_interval,
    )
    return AppBuilt(
        app=app,
        runtime=built.runtime,
        core=built.core,
        ledger=built.ledger,
        state=built.state,
        views=built.views,
    )


@contextmanager
def unserved() -> Iterator[str]:
    """A loopback URL nothing answers on, and the bound socket that keeps it that way.

    The socket is bound but never listens, so the kernel refuses a connection instead of another
    process answering on a port this test only sampled.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{int(sock.getsockname()[1])}"


@contextmanager
def served(app: Any) -> Iterator[str]:
    """Serve ``app`` on a free loopback port in a thread; yield its base URL.

    A synchronous client (``OwnerClient``, ``ppma``'s commands) cannot share this thread's event
    loop with the server, so the server gets a thread and a loop of its own. The port is asked
    for as 0 and read back once the socket exists, so nothing can take it in between.
    """
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, name="test-server", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert thread.is_alive(), "the server exited before it started"
            assert time.monotonic() < deadline, "the server did not start in 30s"
            time.sleep(0.01)
        yield f"http://127.0.0.1:{_port(server)}"
    finally:
        server.should_exit = True
        thread.join(timeout=30)


def _port(server: uvicorn.Server) -> int:
    """The port uvicorn actually bound."""
    return int(server.servers[0].sockets[0].getsockname()[1])


def manifest(app: str = "notes", *, version: str = "1.0.0") -> AppManifest:
    """A minimal valid manifest (no tools); enough to ungate standard commands."""
    return AppManifest(app=app, version=version, display_name=app.title())


def event(
    space: str,
    type_: str,
    *,
    app: str = "notes",
    payload: Mapping[str, Any] | None = None,
    causation_id: str | None = None,
    id: str | None = None,
    occurred_at: datetime | None = None,
) -> Message:
    """An inbound app event (``kind="event"``).

    ``id`` and ``occurred_at`` default to a fresh ULID and now; a scenario step may pin
    them to prove idempotency and time integrity (#2047).
    """
    return Message(
        id=id if id is not None else new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=space,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=occurred_at if occurred_at is not None else datetime.now(UTC),
        causation_id=causation_id,
        payload=dict(payload or {}),
    )


def command(space: str, type_: str, target: str, *, app: str = "notes") -> Message:
    """An inbound command (``kind="command"``); used only to prove commands are rejected."""
    now = datetime.now(UTC)
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space=space,
        source=Source(app=app, app_version="0.1.0"),
        target=target,
        occurred_at=now,
        expires_at=now + timedelta(hours=1),
        payload={},
        confidence=0.8,
        rationale="test command",
        decision_id=new_ulid(),
    )


@asynccontextmanager
async def running_backend(
    root: Path, *, heartbeat_interval: float = 0.05, auth: Authenticator | None = None
) -> AsyncIterator[AppBuilt]:
    """Build a fake-backed app and start/stop its Runtime around the test."""
    built = build_app(root, heartbeat_interval=heartbeat_interval, auth=auth)
    await built.runtime.start()
    try:
        yield built
    finally:
        await built.runtime.stop()


def json_body(obj: BaseModel | dict[str, Any] | list[Any]) -> bytes:
    """Serialize a contract model (or raw JSON-able object) to request-body bytes."""
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj).encode("utf-8")


async def open_stream(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
    start_timeout: float | None = 10.0,
    client: tuple[str, int] = ("127.0.0.1", 50000),
) -> tuple[int, list[tuple[bytes, bytes]], AsyncGenerator[bytes, None]]:
    """Start one ASGI request and return its status, headers and a streaming body iterator.

    ``start_timeout`` bounds the wait for the response to start (``None``: no bound, for a route
    that answers only once slow work is done, such as a live ``/_demo/drain``). ``client`` is the
    peer address; the default is loopback, as for a local app.
    """
    header_items = dict(headers or {})
    base, _, query = path.partition("?")
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": base,
        "raw_path": base.encode("latin-1"),
        "query_string": query.encode("latin-1"),
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in header_items.items()
        ],
        "server": ("testserver", 80),
        "client": client,
        "root_path": "",
    }

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    request_body = [body]

    async def receive() -> dict[str, Any]:
        if request_body:
            return {"type": "http.request", "body": request_body.pop(0), "more_body": False}
        # Park forever: the app's disconnect listener waits here while we stream.
        blocker = asyncio.Event()
        await blocker.wait()
        raise AssertionError("unreachable: a test never sends http.disconnect")

    async def send(message: dict[str, Any]) -> None:
        await queue.put(message)

    task = asyncio.create_task(app(scope, receive, send))

    try:
        async with asyncio.timeout(start_timeout):
            while True:
                message = await queue.get()
                if message["type"] == "http.response.start":
                    status: int = message["status"]
                    header_list: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                    break
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise

    async def body_iter() -> AsyncGenerator[bytes, None]:
        try:
            while True:
                message = await queue.get()
                if message["type"] != "http.response.body":
                    continue
                chunk = message.get("body", b"")
                more = message.get("more_body", False)
                if chunk:
                    yield chunk
                if not more:
                    return
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return status, header_list, body_iter()


async def request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
    start_timeout: float | None = 10.0,
    client: tuple[str, int] = ("127.0.0.1", 50000),
) -> Response:
    """Run one request to completion and return the full response (``start_timeout``: as in
    ``open_stream``)."""
    status, header_list, body_iter = await open_stream(
        app,
        method,
        path,
        headers=headers,
        body=body,
        start_timeout=start_timeout,
        client=client,
    )
    chunks: list[bytes] = []
    async for chunk in body_iter:
        chunks.append(chunk)
    return Response(status=status, headers=header_list, body=b"".join(chunks))


async def read_sse(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
    predicate: Callable[[SseEvent], bool] | None = None,
    max_events: int | None = None,
) -> tuple[int, list[tuple[bytes, bytes]], list[SseEvent]]:
    """Stream one SSE request, collecting events until ``predicate``/``max_events`` or the end.

    Raises ``TimeoutError`` if the stream neither satisfies ``predicate`` nor ends within
    ``timeout`` — so a bug fails the test instead of hanging.
    """
    status, header_list, body_iter = await open_stream(
        app, method, path, headers=headers, body=body
    )
    events: list[SseEvent] = []
    try:
        with anyio.fail_after(timeout):
            async for chunk in body_iter:
                for sse in parse_sse(chunk.decode("utf-8").splitlines(keepends=True)):
                    events.append(sse)
                    if predicate is not None and predicate(sse):
                        return status, header_list, events
                    if max_events is not None and len(events) >= max_events:
                        return status, header_list, events
    finally:
        await body_iter.aclose()
    return status, header_list, events
