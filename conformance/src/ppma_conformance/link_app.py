"""A loopback fake connector for black-box linking tests; speaks HTTP, never imports PPMA."""

import asyncio
import json
import secrets
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from ppma_contracts import __version__
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

STREAM_START_TIMEOUT = 10
"""Seconds to wait for the stream's response headers; also the client's connect budget."""


class FakeLinkApp:
    """Pairing endpoint plus a real north stream consumer and app.status reporter."""

    def __init__(self, discovery: Path, app_id: str = "fakeconnector") -> None:
        self.app_id = app_id
        self.key = secrets.token_urlsafe(32)
        self.discovery = discovery / f"{app_id}.json"
        self.connection: dict[str, str] | None = None
        self._reader: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._started = threading.Event()
        self.errors: list[str] = []
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # Credentials and request bodies never go to test logs.

            def do_GET(self) -> None:
                self._handle("GET")

            def do_PUT(self) -> None:
                self._handle("PUT")

            def do_DELETE(self) -> None:
                self._handle("DELETE")

            def _handle(self, method: str) -> None:
                status = 200
                body: Any = {}
                if self.headers.get("X-PPMA-Pairing-Key") != app.key:
                    status = 403
                elif method == "GET" and self.path == "/_ppma/descriptor":
                    body = {
                        "protocol": 1,
                        "kind": "connector",
                        "contract_version": __version__,
                        "manifest": {
                            "app": app.app_id,
                            "version": "1",
                            "display_name": "Fake connector",
                        },
                    }
                elif self.path == "/_ppma/connection" and method == "PUT":
                    data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    try:
                        app.disconnect()
                        app.connection = json.loads(data)
                        app.connect()
                    except RuntimeError as exc:
                        # A stream that never starts or never stops answers a status instead of
                        # escaping this handler: the bridge must read a defined failure to roll
                        # back on, and the fixture must not keep a link it never streamed for a
                        # later close() to trip over.
                        app.connection = None
                        status = 502
                        body = {"detail": str(exc)}
                elif self.path == "/_ppma/connection" and method == "DELETE":
                    try:
                        app.disconnect()
                    except RuntimeError as exc:
                        # A stream that will not stop is answered like any other failed teardown:
                        # escaping the handler would drop the socket with no status and leave the
                        # link set, so the runner's last assertion would fail without saying why.
                        status = 502
                        body = {"detail": str(exc)}
                    finally:
                        # Forgiven either way: a link this fixture can no longer stream is not a
                        # link it should still report as one.
                        app.connection = None
                else:
                    status = 404
                encoded = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self._server = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        """Publish discovery only after the fake endpoint is listening."""
        self.discovery.parent.mkdir(parents=True, exist_ok=True)
        self._server.start()
        self.discovery.write_text(
            json.dumps(
                {
                    "app_id": self.app_id,
                    "address": self.address,
                    "pairing_key": self.key,
                }
            ),
            encoding="utf-8",
        )

    def connect(self) -> None:
        """Open the same north stream as any native App, with its own minted credential."""
        if self.connection is None:
            raise RuntimeError("fake connector has no link")
        self._started.clear()
        self._reader = threading.Thread(target=self._run, daemon=True)
        self._reader.start()
        if not self._started.wait(STREAM_START_TIMEOUT):
            # Stop the reader before reporting. Left running, it would surface as a teardown
            # error from close() and hide why the stream never started.
            try:
                self.disconnect()
            except RuntimeError as exc:
                raise RuntimeError(f"fake connector stream did not start ({exc})") from exc
            raise RuntimeError("fake connector stream did not start")

    def _run(self) -> None:
        asyncio.run(self._consume())

    async def _consume(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        connection = self.connection
        assert connection is not None

        async def read() -> None:
            async with (
                # A stream has no read timeout, but a connect that never answers must not wedge
                # the reader thread.
                httpx.AsyncClient(
                    trust_env=False, timeout=httpx.Timeout(None, connect=STREAM_START_TIMEOUT)
                ) as client,
                client.stream(
                    "GET",
                    f"{connection['ppma_url']}/v0/spaces/{connection['space']}/stream",
                    params={"app": self.app_id},
                    headers={"Authorization": f"Bearer {connection['token']}"},
                ) as response,
            ):
                response.raise_for_status()
                self._started.set()
                async for _ in response.aiter_lines():
                    pass

        reader = asyncio.create_task(read())
        stopped = asyncio.create_task(self._stop.wait())
        try:
            done, _ = await asyncio.wait((reader, stopped), return_when=asyncio.FIRST_COMPLETED)
            if reader in done:
                reader.result()
        except (httpx.HTTPError, httpx.StreamError) as exc:
            # StreamError (a RuntimeError, not an HTTPError) is what httpx raises when the stream
            # object is closed under the reader, so catching HTTPError alone would leave the
            # reader dying with a traceback while ``errors`` stayed empty.
            self.errors.append(f"fake connector stream failed: {exc!r}")
        finally:
            reader.cancel()
            stopped.cancel()
            await asyncio.gather(reader, stopped, return_exceptions=True)

    def disconnect(self) -> None:
        """Close only the stream thread owned by this fixture."""
        reader = self._reader
        if reader is not None:
            # Given up on before the join, so a thread that outlives it — one wedged behind an
            # event loop that never comes back — is not kept here for a later close() to raise
            # the same failure over, after the link it belonged to has already been forgotten.
            self._reader = None
            if self._loop is not None and self._stop is not None and self._loop.is_running():
                self._loop.call_soon_threadsafe(self._stop.set)
            reader.join(timeout=10)
            if reader.is_alive():
                raise RuntimeError("fake connector stream did not stop")

    def status(self, state: str, reason: str) -> tuple[Message, httpx.Response]:
        """Report an upstream condition through ordinary app-authenticated ingress."""
        assert self.connection is not None
        message = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type="app.status",
            space=self.connection["space"],
            source=Source(app=self.app_id, app_version="1"),
            occurred_at=datetime.now(UTC),
            payload={"state": state, "reason": reason, "since": datetime.now(UTC).isoformat()},
        )
        with httpx.Client(trust_env=False) as client:
            response = client.post(
                f"{self.connection['ppma_url']}/v0/spaces/{message.space}/messages",
                headers={"Authorization": f"Bearer {self.connection['token']}"},
                json={"messages": [message.model_dump(mode="json")]},
            )
        return message, response

    def close(self) -> None:
        """Stop the fixture without touching any user process or discovery record."""
        try:
            self.disconnect()
        finally:
            # Runs even when a stream would not stop: the endpoint, its thread and the discovery
            # record outlive the test that owns them otherwise, and a later poll for available
            # Apps can pick the dead endpoint up from the record left behind.
            self.server.shutdown()
            self.server.server_close()
            self._server.join(timeout=5)
            self.discovery.unlink(missing_ok=True)
