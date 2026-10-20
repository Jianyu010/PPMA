"""Loopback-only, scripted HTTP engine for offline HyperAgent conformance (#161).

No model, provider, key, external network or persistent data is involved. A missing
script returns 503, rather than silently answering an unexpected physical call.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_REQUEST_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class EngineReply:
    """One physical HTTP response, consumed exactly once in FIFO order."""

    content: str = ""
    status: int = 200
    delay: float = 0.0
    disconnect: bool = False
    finish_reason: str = "stop"
    option: str | None = None


class FakeEngineServer:
    """Context-managed, isolated OpenAI chat and typed decision test server.

    The server accepts requests only on the loopback interface and is intentionally
    not a production adapter. Requests are recorded for test assertions.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: deque[EngineReply] = deque()
        self._requests: list[tuple[str, dict[str, Any]]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return  # Never log prompts or credentials in offline CI.

            def _write(self, status: int, payload: dict[str, Any]) -> None:
                encoded = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # An intentionally timed-out client may already be gone.

            def do_POST(self) -> None:
                if self.path not in ("/v1/chat/completions", "/v1/decide"):
                    self._write(404, {"error": "unknown test route"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                    if not 0 <= length <= MAX_REQUEST_BYTES:
                        self._write(413, {"error": "invalid test request size"})
                        return
                    request = json.loads(self.rfile.read(length))
                    if not isinstance(request, dict):
                        raise ValueError("expected object")
                except (ValueError, UnicodeDecodeError):
                    self._write(400, {"error": "malformed test request"})
                    return

                with owner._lock:
                    owner._requests.append((self.path, request))
                    reply = owner._queue.popleft() if owner._queue else EngineReply(status=503)
                if reply.delay:
                    time.sleep(reply.delay)
                if reply.disconnect:
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return
                if reply.status != 200:
                    self._write(reply.status, {"error": "scripted test failure"})
                    return
                if self.path == "/v1/decide":
                    options = request.get("options")
                    if not isinstance(options, list) or reply.option not in options:
                        self._write(422, {"error": "invalid test options"})
                        return
                    self._write(
                        200,
                        {
                            "option": reply.option,
                            "calibrated": False,
                            "model": "fake-engine",
                            "request_id": "fake-decision",
                        },
                    )
                    return
                self._write(
                    200,
                    {
                        "id": "fake-completion",
                        "model": "fake-engine",
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": reply.content},
                                "finish_reason": reply.finish_reason,
                            }
                        ],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 5},
                    },
                )

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True

        def _serve() -> None:
            self._server.serve_forever(poll_interval=0.02)

        self._thread = threading.Thread(target=_serve, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        """The server's ephemeral local v1 API URL."""
        return f"http://127.0.0.1:{self._server.server_port}/v1"

    @property
    def requests(self) -> list[tuple[str, dict[str, Any]]]:
        """Physical requests received, copied under lock."""
        with self._lock:
            return list(self._requests)

    def enqueue(self, *replies: EngineReply) -> None:
        """Script the next physical calls, in order."""
        with self._lock:
            self._queue.extend(replies)

    def close(self) -> None:
        """Release listening socket and server thread, even after client timeouts."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def __enter__(self) -> FakeEngineServer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
