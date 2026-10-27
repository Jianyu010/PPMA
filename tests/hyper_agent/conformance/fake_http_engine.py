"""Local-only scripted engine for offline adapter conformance (#161).

Two routes, both loopback-only: the OpenAI-compatible ``/v1/chat/completions`` and the
typed-decision ``/v1/decide`` the HyperAgent contract describes. No provider SDKs, accounts, API
keys, or outbound requests. The server binds 127.0.0.1 on an ephemeral port; each POST consumes
one scripted response.
"""

from __future__ import annotations

import json
import math
import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, NoReturn, cast

MAX_REQUEST_BYTES = 256 * 1024
CHAT_ROUTE = "/v1/chat/completions"
DECISION_ROUTE = "/v1/decide"
"""A typed decision: one option out of the request's own ``options``, not free text."""
ROUTES = frozenset({CHAT_ROUTE, DECISION_ROUTE})


def _reject_nonfinite(value: str) -> NoReturn:
    """Reject Python-only JSON constants like NaN and Infinity."""
    raise ValueError(f"invalid JSON constant: {value}")


def _parse_finite_float(value: str) -> float:
    """Reject JSON numbers too large to represent as finite floats."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


@dataclass(frozen=True, slots=True)
class EngineReply:
    """One physical request outcome: body, HTTP error, delay, or disconnect."""

    content: str = '{"verdict":"digest"}'
    status: int = 200
    delay_seconds: float = 0.0
    disconnect: bool = False
    malformed_json: bool = False
    finish_reason: str = "stop"
    option: str | None = None
    """The option a typed decision returns; it must be one the request offered."""


class FakeEngine:
    """Thread-safe observations from a local, deterministic scripted engine."""

    def __init__(self, replies: Sequence[EngineReply]) -> None:
        if not replies:
            raise ValueError("at least one scripted reply is required")
        self._replies = tuple(replies)
        self._lock = threading.Lock()
        self._observed = threading.Condition(self._lock)
        self.requests: list[dict[str, Any]] = []
        """Each JSON-object body received, refused ones included; not every physical POST."""
        self._received = 0
        """Every physical POST the handler received, whatever became of its body."""
        self._attempts = 0
        """The script cursor: replies already consumed."""
        self.base_url = ""

    @property
    def calls(self) -> int:
        """Number of physical POSTs received, including every refused request."""
        with self._lock:
            return self._received

    def wait_for_calls(self, count: int, *, timeout: float = 1.0) -> bool:
        """Wait until the handler has observed the given number of physical requests."""
        with self._observed:
            return self._observed.wait_for(lambda: self._received >= count, timeout=timeout)

    def record_request(self, request: dict[str, Any] | None) -> None:
        """Count a physical POST refused before a scripted reply; log its body when it parsed.

        ``None`` is a request whose body never arrived or was not a JSON object, so there is
        nothing to log — but it was still sent, and a probe must be able to see that.
        """
        with self._observed:
            if request is not None:
                self.requests.append(request)
            self._received += 1
            self._observed.notify_all()

    def next_reply(self, request: dict[str, Any]) -> EngineReply | None:
        """Consume one reply, refusing excess requests rather than looping silently."""
        with self._observed:
            self.requests.append(request)
            self._received += 1
            index = self._attempts
            self._attempts += 1
            self._observed.notify_all()
            return self._replies[index] if index < len(self._replies) else None


def _parse_object(raw: bytes) -> dict[str, Any] | None:
    """``raw`` as a JSON object, or ``None`` when it is invalid, not an object, or too deep.

    ``RecursionError``: a body nested deeply enough to exhaust the decoder's stack is
    unparseable, not a reason to drop the connection without an HTTP status.
    """
    try:
        body = json.loads(raw, parse_constant=_reject_nonfinite, parse_float=_parse_finite_float)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _offered_options(body: dict[str, Any]) -> list[str] | None:
    """The decision's offered options, or ``None`` when it offers none to choose from."""
    options = body.get("options")
    if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
        return None
    return options or None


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
        """Emulate the chat-completions and decision routes with bounded JSON input.

        Every refused request is still counted (and logged when its body parsed): a probe that
        sent something malformed must be able to see that it went out, while no scripted reply
        is consumed for it.
        """
        engine = cast(_Server, self.server).engine
        declared = self.headers.get("Content-Length", "")
        if not declared.isdecimal():
            engine.record_request(None)
            self.send_error(411, "Content-Length required")
            return
        # Bound decimal conversion: Python rejects digit strings above its int limit.
        if len(declared) > len(str(MAX_REQUEST_BYTES)):
            engine.record_request(None)
            self.send_error(413, "Content-Length too large")
            return
        size = int(declared)
        if size > MAX_REQUEST_BYTES:
            # Discard the full body in fixed-size chunks before replying. Leaving bytes
            # unread on a closing socket can turn an intended 413 into a TCP reset.
            self.connection.settimeout(1)
            remaining = size
            try:
                while remaining:
                    chunk = self.rfile.read(min(remaining, 64 * 1024))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except (OSError, TimeoutError):
                pass  # An incomplete client body must not hang the offline server.
            engine.record_request(None)
            self.send_error(413)
            return
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("incomplete body")
        except (OSError, ValueError):
            engine.record_request(None)
            self.send_error(400, "incomplete body")
            return
        body = _parse_object(raw)
        if self.path not in ROUTES:
            # The route is unknown, so the status stays 404 whatever the body — but a well-formed
            # body is still what the caller sent, so it is logged when it parses.
            engine.record_request(body)
            self.send_error(404)
            return
        if body is None:
            engine.record_request(None)
            self.send_error(400)
            return
        if self.path == DECISION_ROUTE and _offered_options(body) is None:
            # Refuse before consuming a scripted reply: a malformed probe proves nothing.
            engine.record_request(body)
            self.send_error(400, "a decision needs an options list")
            return
        reply = engine.next_reply(body)
        if reply is None:
            self.send_error(503, "script exhausted")
            return
        if reply.delay_seconds:
            threading.Event().wait(reply.delay_seconds)
        if reply.disconnect:
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        if reply.status != 200:
            data = b'{"error":{"message":"scripted failure"}}'
        elif reply.malformed_json:
            data = b"{not json"
        elif self.path == DECISION_ROUTE:
            offered = _offered_options(body) or []
            if reply.option is None or reply.option not in offered:
                # A decision can only name an option the request offered.
                self.send_error(422, "the scripted option is not offered")
                return
            data = json.dumps(
                {
                    "request_id": "fake-decision-1",
                    "model": "fake-conformance-model",
                    "option": reply.option,
                    "calibrated": False,
                }
            ).encode("utf-8")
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
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    try:
        yield engine
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
