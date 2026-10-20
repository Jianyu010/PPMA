"""Local-only scripted chat-completions server for offline adapter conformance (#161).

No provider SDKs, accounts, API keys, or outbound requests. The server binds
127.0.0.1 on an ephemeral port; each POST consumes one scripted response.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

MAX_REQUEST_BYTES = 256 * 1024


@dataclass(frozen=True, slots=True)
class EngineReply:
    """One physical request outcome: body, HTTP error, delay, or disconnect."""

    content: str = '{"verdict":"digest"}'
    status: int = 200
    delay_seconds: float = 0.0
    disconnect: bool = False
    malformed_json: bool = False
    finish_reason: str = "stop"


class FakeEngine:
    """Thread-safe observations from a local, deterministic scripted engine."""

    def __init__(self, replies: Sequence[EngineReply]) -> None:
        if not replies:
            raise ValueError("at least one scripted reply is required")
        self._replies = tuple(replies)
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self._attempts = 0
        self.base_url = ""

    @property
    def calls(self) -> int:
        """Number of physical POSTs received (including failed POSTs)."""
        with self._lock:
            return self._attempts

    def next_reply(self, request: dict[str, Any]) -> EngineReply | None:
        """Consume one reply, refusing excess requests rather than looping silently."""
        with self._lock:
            self.requests.append(request)
            index = self._attempts
            self._attempts += 1
            return self._replies[index] if index < len(self._replies) else None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, engine: FakeEngine) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.engine = engine


class _Handler(BaseHTTPRequestHandler):

    def log_message(self, format: str, *args: Any) -> None:
        """Never log prompts or credentials from a conformance probe."""

    def do_POST(self) -> None:
        """Emulate only the chat-completions route with bounded JSON input."""
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        size = self.headers.get("Content-Length", "")
        if not size.isdecimal() or int(size) > MAX_REQUEST_BYTES:
            self.send_error(413)
            return
        try:
            body = json.loads(self.rfile.read(int(size)))
        except (ValueError, UnicodeDecodeError):
            self.send_error(400)
            return
        if not isinstance(body, dict):
            self.send_error(400)
            return
        reply = cast(_Server, self.server).engine.next_reply(body)
        if reply is None:
            self.send_error(503, "script exhausted")
            return
        if reply.delay_seconds:
            threading.Event().wait(reply.delay_seconds)
        if reply.disconnect:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()
            return
        if reply.status != 200:
            data = b'{"error":{"message":"scripted failure"}}'
        elif reply.malformed_json:
            data = b'{not json'
        else:
            data = json.dumps(
                {
                    "id": "fake-http-engine-1",
                    "model": "fake-conformance-model",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": reply.content},
                            "finish_reason": reply.finish_reason,
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 5},
                }
            ).encode("utf-8")
        try:
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # Expected when a client times out or cancels the request.
            pass


@contextmanager
def fake_http_engine(replies: Sequence[EngineReply]) -> Iterator[FakeEngine]:
    """Run the scripted engine on ephemeral loopback; always stop its listener."""
    engine = FakeEngine(replies)
    server = _Server(engine)
    engine.base_url = f"http://127.0.0.1:{server.server_port}/v1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield engine
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise RuntimeError("fake HTTP engine failed to terminate")
