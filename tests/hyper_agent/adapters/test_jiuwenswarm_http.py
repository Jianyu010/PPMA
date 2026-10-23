"""Offline regressions for the JiuwenSwarm A2A HTTP egress (#807).

Every socket here is loopback: a fake gateway on 127.0.0.1 stands in for the pinned
JiuwenSwarm release, so the endpoint, trust and redirect rules are exercised without a live
gateway, credentials or model calls.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import JiuwenSwarmA2AHarness
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    AGENT_CARD_PATH,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    PROTOCOL_VERSION,
    A2AEgressError,
    A2AEndpoint,
    A2AHttpTransport,
    DeploymentAttestation,
    InFlightCeiling,
    LazyA2AHttpTransport,
    _read_json,
    fetch_agent_card,
    read_agent_card,
)
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel


@dataclass(frozen=True)
class _Reply:
    """One scripted gateway answer."""

    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict)
    drip: float | None = None
    """Seconds to wait between body bytes, so a slow-dripping gateway can be exercised."""


def _attested(**updates: Any) -> DeploymentAttestation:
    fields: dict[str, Any] = {
        "version": "v0.2.7",
        "tools": "disabled",
        "reasoning_exposed": False,
    }
    fields.update(updates)
    return DeploymentAttestation(**fields)


class _Gateway(ThreadingHTTPServer):
    """Loopback gateway that records requests and answers from a script."""

    requests: list[dict[str, Any]]
    replies: list[_Reply]
    factory: Callable[[dict[str, Any]], _Reply] | None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _answer(self) -> None:
        gateway = cast(_Gateway, self.server)
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        gateway.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )
        if gateway.factory is not None:
            reply = gateway.factory(gateway.requests[-1])
        elif gateway.replies:
            reply = gateway.replies.pop(0)
        else:
            reply = _Reply()
        self.send_response(reply.status)
        for key, value in reply.headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(reply.body)))
        self.end_headers()
        if reply.drip is None:
            self.wfile.write(reply.body)
            return
        for byte in reply.body:
            self.wfile.write(bytes([byte]))
            self.wfile.flush()
            time.sleep(reply.drip)

    do_GET = _answer
    do_POST = _answer

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test log quiet; nothing here is user data."""


@contextmanager
def _gateway(
    replies: Sequence[_Reply] = (),
    factory: Callable[[dict[str, Any]], _Reply] | None = None,
) -> Iterator[_Gateway]:
    server = _Gateway(("127.0.0.1", 0), _Handler)
    server.requests = []
    server.replies = list(replies)
    server.factory = factory
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _endpoint(server: _Gateway) -> A2AEndpoint:
    """A gateway named by DNS but pinned to loopback, as a local deployment is."""

    def resolve(host: str, port: int) -> tuple[str, ...]:
        assert host == "gateway.test"
        return ("127.0.0.1",)

    port = cast(tuple[str, int], server.server_address)[1]
    return A2AEndpoint.parse(
        f"http://gateway.test:{port}/a2a", resolve=resolve, allow_plain_http=True
    )


def _transport(server: _Gateway, token: str | None = None) -> A2AHttpTransport:
    """An attested transport aimed at the loopback gateway under test."""

    return A2AHttpTransport(_endpoint(server), attestation=_attested(), token=token)


def test_loopback_http_needs_an_explicit_switch_and_pins_the_address() -> None:
    def resolve(host: str, port: int) -> tuple[str, ...]:
        return ("127.0.0.1",)

    with pytest.raises(A2AEgressError):
        A2AEndpoint.parse("http://127.0.0.1:19100/a2a", resolve=resolve)
    endpoint = A2AEndpoint.parse(
        "http://127.0.0.1:19100/a2a", resolve=resolve, allow_plain_http=True
    )
    assert (endpoint.host, endpoint.port, endpoint.address) == ("127.0.0.1", 19100, "127.0.0.1")
    assert endpoint.loopback is True

    # A loopback address written the IPv6-mapped way is still loopback, not a remote host.
    mapped = A2AEndpoint.parse(
        "http://127.0.0.1:19100/a2a",
        resolve=lambda h, p: ("::ffff:127.0.0.1",),
        allow_plain_http=True,
    )
    assert mapped.loopback is True


@pytest.mark.parametrize(
    "addresses",
    [
        ("10.0.0.7",),
        ("169.254.169.254",),
        ("127.0.0.1", "93.184.216.34"),
        ("fe80::1",),
        # An IPv4 address carried inside IPv6: mapped, NAT64, 6to4 and Teredo all reach it.
        ("::ffff:10.0.0.7",),
        ("64:ff9b::a9fe:a9fe",),
        ("64:ff9b:1::a9fe:a9fe",),
        ("2002:a9fe:a9fe::",),
        ("2001:0:53aa:64c:0:0:a9fe:a9fe",),
    ],
)
def test_remote_endpoints_refuse_non_public_answers(addresses: tuple[str, ...]) -> None:
    with pytest.raises(A2AEgressError):
        A2AEndpoint.parse("https://gateway.example/a2a", resolve=lambda h, p: addresses)


def test_remote_http_is_refused_even_with_the_loopback_switch() -> None:
    with pytest.raises(A2AEgressError):
        A2AEndpoint.parse(
            "http://gateway.example/a2a",
            resolve=lambda h, p: ("93.184.216.34",),
            allow_plain_http=True,
        )


def test_a_public_https_endpoint_is_admitted() -> None:
    endpoint = A2AEndpoint.parse(
        "https://gateway.example/a2a", resolve=lambda h, p: ("93.184.216.34",)
    )
    assert endpoint.loopback is False
    assert endpoint.port == 443


@pytest.mark.parametrize(
    "url",
    [
        "ftp://gateway.test/a2a",
        "https://user:secret@gateway.test/a2a",
        "https://gateway.test/a2a#fragment",
        "https://gateway.test/a2a?token=secret",
        "https://gateway.test/a2a?",
        "https://gateway.test/a2a#",
        "https://gateway.test:0/a2a",
        "https:///a2a",
        "https://gate way.test/a2a",
    ],
)
def test_malformed_endpoints_are_refused(url: str) -> None:
    with pytest.raises(A2AEgressError):
        A2AEndpoint.parse(url, resolve=lambda h, p: ("93.184.216.34",))


def test_a_name_without_an_address_is_refused() -> None:
    with pytest.raises(A2AEgressError):
        A2AEndpoint.parse("https://gateway.example/a2a", resolve=lambda h, p: ())


@pytest.mark.parametrize(
    "attestation",
    [
        _attested(tools="enabled"),
        _attested(reasoning_exposed=True),
        _attested(version=" "),
        _attested(version="v0.2.6"),
    ],
)
def test_transport_refuses_a_deployment_that_can_leak_or_act(
    attestation: DeploymentAttestation,
) -> None:
    endpoint = A2AEndpoint.parse(
        "https://gateway.example/a2a", resolve=lambda h, p: ("93.184.216.34",)
    )
    with pytest.raises(A2AEgressError):
        A2AHttpTransport(endpoint, attestation=attestation)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf"), float("-inf")])
def test_transport_refuses_an_unusable_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="finite and positive"):
        A2AHttpTransport(_remote_endpoint(), attestation=_attested(), timeout=timeout)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf"), float("-inf")])
def test_agent_card_probe_refuses_an_unusable_timeout_before_egress(timeout: float) -> None:
    called = False

    def get(endpoint: A2AEndpoint, headers: Mapping[str, str], admitted_timeout: float) -> object:
        nonlocal called
        called = True
        return {}

    with pytest.raises(ValueError, match="finite and positive"):
        fetch_agent_card(_remote_endpoint(), attestation=_attested(), timeout=timeout, get=get)
    assert called is False


def test_request_reaches_the_pinned_address_with_the_configured_host_name() -> None:
    with _gateway([_Reply(body=b'{"ok":true}')]) as server:
        transport = _transport(server, token="OWNER_TOKEN")
        answer = asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        assert answer == {"ok": True}
        (request,) = server.requests
        port = cast(tuple[str, int], server.server_address)[1]
    assert request["method"] == "POST"
    assert request["path"] == "/a2a"
    assert request["headers"]["host"] == f"gateway.test:{port}"
    assert request["headers"]["authorization"] == "Bearer OWNER_TOKEN"
    assert request["headers"]["a2a-version"] == PROTOCOL_VERSION
    assert json.loads(request["body"]) == {"jsonrpc": "2.0", "id": "r1"}


def test_a_redirect_is_refused_and_never_forwarded() -> None:
    replies = [_Reply(status=302, headers={"Location": "https://elsewhere.example/a2a"})]
    with _gateway(replies) as server:
        transport = _transport(server, token="OWNER_TOKEN")
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        assert len(server.requests) == 1
    assert (caught.value.status, caught.value.transient) == (302, False)


def test_a_rate_limited_reply_is_reported_as_transient_but_stays_permanent() -> None:
    with _gateway([_Reply(status=429)]) as server:
        transport = _transport(server)
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    error = caught.value
    assert (error.status, error.transient) == (429, True)
    assert isinstance(error, PermanentInferenceError)
    # The request reached the gateway, so the failure reports one egress, not zero.
    assert error.calls == 1


def test_an_unreachable_gateway_is_reported_as_transient() -> None:
    with _gateway() as server:
        transport = _transport(server)
        asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        # The gateway is closed below, so the second request finds no listener.
    with pytest.raises(A2AEgressError) as caught:
        asyncio.run(transport({"jsonrpc": "2.0", "id": "r2"}))
    assert (caught.value.status, caught.value.transient) == (None, True)
    # A send that may have started before the socket failed is never reported as no egress.
    assert caught.value.calls == 1


def test_a_lazy_transport_reads_its_token_at_send_time_not_when_built() -> None:
    reads: list[str] = []

    def token() -> str | None:
        reads.append("read")
        return "OWNER_TOKEN"

    with _gateway() as server:
        port = cast(tuple[str, int], server.server_address)[1]
        transport = LazyA2AHttpTransport(
            f"http://127.0.0.1:{port}/a2a",
            attestation=_attested(),
            token=token,
            allow_plain_http=True,
        )
        assert reads == []  # building a slot's transport touches no vault and no network
        asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        (request,) = server.requests
    assert reads == ["read"]
    assert request["headers"]["authorization"] == "Bearer OWNER_TOKEN"


def test_an_unreadable_lazy_token_refuses_before_anything_is_sent() -> None:
    def token() -> str | None:
        raise RuntimeError("keychain LOCKED_SECRET is unavailable")

    with _gateway() as server:
        port = cast(tuple[str, int], server.server_address)[1]
        transport = LazyA2AHttpTransport(
            f"http://127.0.0.1:{port}/a2a",
            attestation=_attested(),
            token=token,
            allow_plain_http=True,
        )
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        assert server.requests == []
    assert caught.value.calls == 0
    assert "LOCKED_SECRET" not in str(caught.value)


def test_a_lazy_transport_admits_its_endpoint_only_on_the_first_send() -> None:
    """Saving a backend never resolves a host; the send does, and a refusal is zero-egress."""
    # The refused scheme proves the point without making the test depend on a DNS answer.
    transport = LazyA2AHttpTransport("ftp://gateway.invalid/a2a", attestation=_attested())
    with pytest.raises(A2AEgressError) as caught:
        asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    assert caught.value.calls == 0


def test_a_dripped_response_cannot_hold_the_call_past_the_timeout() -> None:
    # 220 bytes at 20 ms each is ~4.4 s if the reader waits for the whole body; the budget is
    # 0.2 s, so this only passes when one receive, not one body, is what a read returns.
    replies = [_Reply(body=b'{"ok":true}' * 20, drip=0.02)]
    with _gateway(replies) as server:
        transport = A2AHttpTransport(_endpoint(server), attestation=_attested(), timeout=0.2)
        started = time.monotonic()
        with pytest.raises(A2AEgressError):
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
        elapsed = time.monotonic() - started
    assert elapsed < 1.5


class _Clock:
    """A monotonic clock the fake response advances, so a deadline expires mid-body."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


class _CappedResponse:
    """A body of exactly the cap that costs time per receive and never ends."""

    def __init__(self, clock: _Clock, body: bytes, cost: float) -> None:
        self._clock = clock
        self._body = body
        self._cost = cost
        self.receives = 0

    def read1(self, size: int) -> bytes:
        if not self._body:
            raise TimeoutError("the fake gateway stalled")
        self.receives += 1
        chunk, self._body = self._body[:size], self._body[size:]
        self._clock.now += self._cost
        return chunk

    def __enter__(self) -> _CappedResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FakeOpener:
    """An opener that hands back one prepared response."""

    def __init__(self, response: _CappedResponse) -> None:
        self._response = response

    def open(self, request: urllib.request.Request, timeout: float | None = None) -> Any:
        return self._response


def test_the_overflow_probe_is_behind_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cap-length body that uses up the budget is refused, not probed with a second wait."""
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    response = _CappedResponse(clock, b"x" * MAX_RESPONSE_BYTES, cost=0.05)
    request = urllib.request.Request("https://gateway.example/a2a")
    opener = cast(urllib.request.OpenerDirector, _FakeOpener(response))
    with pytest.raises(A2AEgressError) as caught:
        _read_json(opener, request, 0.05)
    assert str(caught.value) == "A2A gateway response exceeded the time budget"
    # One receive delivered the whole cap; the probe never got its own blocking read.
    assert response.receives == 1


def test_a_token_never_appears_in_a_transport_error() -> None:
    with _gateway([_Reply(status=500)]) as server:
        transport = _transport(server, token="OWNER_TOKEN")
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    assert "OWNER_TOKEN" not in str(caught.value)


def test_an_oversized_response_is_refused() -> None:
    oversized = b"x" * (MAX_RESPONSE_BYTES + 1)
    with _gateway([_Reply(body=oversized)]) as server:
        transport = _transport(server)
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    assert caught.value.calls == 1


def test_a_body_that_is_not_json_reports_the_call_it_made() -> None:
    with _gateway([_Reply(body=b"not json")]) as server:
        transport = _transport(server)
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    assert caught.value.calls == 1


def test_an_oversized_request_is_refused_before_it_is_sent() -> None:
    oversized = {"jsonrpc": "2.0", "id": "r1", "params": {"text": "x" * MAX_REQUEST_BYTES}}
    with _gateway() as server:
        transport = _transport(server)
        with pytest.raises(A2AEgressError) as caught:
            asyncio.run(transport(oversized))
        assert server.requests == []
    # Nothing was sent, so this refusal is the one case that reports zero egress.
    assert caught.value.calls == 0


def test_a_cancelled_call_leaves_the_shared_thread_pool_free() -> None:
    started = threading.Event()
    release = threading.Event()
    names: list[str] = []

    def post(
        endpoint: A2AEndpoint, headers: Any, body: bytes, timeout: float, limit: int
    ) -> object:
        names.append(threading.current_thread().name)
        started.set()
        release.wait(5)
        return {}

    transport = A2AHttpTransport(_remote_endpoint(), attestation=_attested(), post=post)

    async def scenario() -> None:
        task = asyncio.create_task(transport({"jsonrpc": "2.0", "id": "r1"}))
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The abandoned POST still runs, but on the transport's own worker: work routed to the
        # loop's shared executor is not stuck behind it.
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 5) == "free"

    try:
        asyncio.run(asyncio.wait_for(scenario(), 10))
    finally:
        release.set()
    assert names
    assert names[0].startswith("ppma-a2a-egress")


def test_a_cancelled_dispatch_never_delays_the_next_one() -> None:
    first_started = threading.Event()
    release = threading.Event()
    sent: list[str] = []

    def post(
        endpoint: A2AEndpoint, headers: Any, body: bytes, timeout: float, limit: int
    ) -> object:
        call_id = json.loads(body)["id"]
        sent.append(call_id)
        if call_id == "r1":
            first_started.set()
            release.wait(10)
        return {"id": call_id}

    transport = A2AHttpTransport(_remote_endpoint(), attestation=_attested(), post=post)

    async def scenario() -> object:
        first = asyncio.create_task(transport({"jsonrpc": "2.0", "id": "r1"}))
        for _ in range(200):
            if first_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert first_started.is_set()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        # The abandoned request is still on the wire, and this one must not wait for it.
        return await asyncio.wait_for(transport({"jsonrpc": "2.0", "id": "r2"}), 5)

    try:
        answer = asyncio.run(asyncio.wait_for(scenario(), 15))
    finally:
        release.set()
    assert answer == {"id": "r2"}
    assert sent == ["r1", "r2"]


def test_a_settled_failure_nobody_awaits_is_not_reported_unretrieved() -> None:
    """A dispatch whose outcome is dropped must not leave an asyncio traceback behind."""
    error = A2AEgressError("A2A gateway refused the request (HTTP 429)", status=429, transient=True)

    async def scenario() -> list[str]:
        loop = asyncio.get_running_loop()
        reports: list[str] = []

        def record(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            reports.append(str(context.get("message", "")))

        previous = loop.get_exception_handler()
        loop.set_exception_handler(record)
        try:
            # A box, not a bare local: the future must be collectable, because an unretrieved
            # failure is only reported from the future's destructor.
            box: dict[str, asyncio.Future[object]] = {"outcome": loop.create_future()}
            box["outcome"].add_done_callback(A2AHttpTransport._consume)
            A2AHttpTransport._settle(loop, box["outcome"], error=error)
            for _ in range(10):
                await asyncio.sleep(0)
                if box["outcome"].done():
                    break
            assert box["outcome"].done()
            box.clear()
            gc.collect()
            await asyncio.sleep(0)
        finally:
            loop.set_exception_handler(previous)
        return reports

    assert asyncio.run(scenario()) == []


def test_a_dispatch_beyond_the_in_flight_ceiling_is_refused() -> None:
    started = threading.Event()
    release = threading.Event()

    def post(
        endpoint: A2AEndpoint, headers: Any, body: bytes, timeout: float, limit: int
    ) -> object:
        started.set()
        release.wait(10)
        return {}

    transport = A2AHttpTransport(
        _remote_endpoint(),
        attestation=_attested(),
        post=post,
        ceiling=InFlightCeiling(1),
    )

    async def scenario() -> None:
        first = asyncio.create_task(transport({"jsonrpc": "2.0", "id": "r1"}))
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        with pytest.raises(A2AEgressError) as caught:
            await transport({"jsonrpc": "2.0", "id": "r2"})
        assert caught.value.calls == 0
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    try:
        asyncio.run(asyncio.wait_for(scenario(), 10))
    finally:
        release.set()


def test_a_lazy_transport_shares_one_in_flight_ceiling_across_sends() -> None:
    """A transport built per send must not reset the count that bounds abandoned workers."""
    lazy = LazyA2AHttpTransport(
        "http://127.0.0.1:9/a2a", attestation=_attested(), allow_plain_http=True
    )
    built = [lazy._build() for _ in range(3)]
    assert built[0]._ceiling is built[1]._ceiling is built[2]._ceiling


def test_the_reply_bound_grows_with_the_echoed_request() -> None:
    """The pinned gateway echoes the prompt, so the read cap follows the request it answers."""
    seen: list[int] = []

    def post(
        endpoint: A2AEndpoint, headers: Any, body: bytes, timeout: float, limit: int
    ) -> object:
        seen.append(limit)
        return {"jsonrpc": "2.0", "id": "r1"}

    transport = A2AHttpTransport(
        _remote_endpoint(),
        attestation=_attested(),
        post=post,
        max_request_bytes=4 * MAX_RESPONSE_BYTES,
    )
    prompt = "x" * (MAX_RESPONSE_BYTES + 1)
    asyncio.run(transport({"jsonrpc": "2.0", "id": "r1", "params": {"prompt": prompt}}))
    assert seen, "the request left the transport"
    assert seen[0] > len(prompt), "an echoed prompt of this size still fits the read bound"
    assert seen[0] > MAX_RESPONSE_BYTES


def test_a_worker_that_cannot_start_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse_start(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse_start)
    transport = A2AHttpTransport(_remote_endpoint(), attestation=_attested())
    with pytest.raises(A2AEgressError) as caught:
        asyncio.run(transport({"jsonrpc": "2.0", "id": "r1"}))
    assert caught.value.calls == 0


def _card(**updates: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": "JiuwenSwarm Gateway A2A Server",
        "version": "0.1.0",
        "protocolVersion": PROTOCOL_VERSION,
        "url": "https://gateway.example/a2a",
    }
    fields.update(updates)
    return fields


def _remote_endpoint() -> A2AEndpoint:
    return A2AEndpoint.parse("https://gateway.example/a2a", resolve=lambda h, p: ("93.184.216.34",))


def test_agent_card_is_read_from_the_pinned_origin() -> None:
    card = read_agent_card(_card(), _remote_endpoint())
    assert card.protocol_version == PROTOCOL_VERSION
    assert card.url == "https://gateway.example/a2a"


def test_agent_card_accepts_the_interface_shape() -> None:
    card = _card(
        url=None,
        supported_interfaces=[
            {"url": "https://gateway.example/a2a", "protocol_version": PROTOCOL_VERSION}
        ],
    )
    assert read_agent_card(card, _remote_endpoint()).url == "https://gateway.example/a2a"


@pytest.mark.parametrize(
    "card",
    [
        _card(url="https://elsewhere.example/a2a"),
        _card(url="http://gateway.example/a2a"),
        _card(url="https://gateway.example:444/a2a"),
        _card(url="https://gateway.example:0/a2a"),
        _card(url="https://user:secret@gateway.example/a2a"),
        _card(url="https://gateway.example/a2a?token=secret"),
        _card(url="https://gateway.example/a2a#fragment"),
        _card(url="https://gateway.example/a2a?"),
        _card(url="https://gateway.example/a2a#"),
        _card(protocolVersion="0.3.0"),
        _card(protocolVersion=None),
        _card(name=""),
        {},
    ],
)
def test_agent_card_from_another_origin_or_protocol_is_refused(
    card: dict[str, Any],
) -> None:
    with pytest.raises(A2AEgressError):
        read_agent_card(card, _remote_endpoint())


def test_agent_card_probe_reads_the_pinned_origin() -> None:
    with _gateway() as server:
        endpoint = _endpoint(server)
        card = _card(url=f"{endpoint.origin}/a2a")
        server.replies = [_Reply(body=json.dumps(card).encode())]
        admitted = fetch_agent_card(endpoint, attestation=_attested())
        assert server.requests[0]["method"] == "GET"
        assert server.requests[0]["path"] == AGENT_CARD_PATH
    assert admitted.name.startswith("JiuwenSwarm")


def test_a_refused_card_probe_reports_the_egress_it_made() -> None:
    with _gateway() as server:
        endpoint = _endpoint(server)
        server.replies = [
            _Reply(body=json.dumps(_card(url="https://elsewhere.example/a2a")).encode())
        ]
        with pytest.raises(A2AEgressError) as caught:
            fetch_agent_card(endpoint, attestation=_attested())
    assert caught.value.calls == 1


def test_one_dispatch_round_trips_through_the_harness_and_the_pinned_gateway(
    tmp_path: Path,
) -> None:
    def answer(request: dict[str, Any]) -> _Reply:
        payload = json.loads(request["body"])
        message = payload["params"]["message"]
        result = {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "task": {
                    "id": f"task-{payload['id']}",
                    "contextId": message["contextId"],
                    "status": {"state": "TASK_STATE_COMPLETED"},
                    "artifacts": [{"name": "response", "parts": [{"text": "bounded answer"}]}],
                }
            },
        }
        return _Reply(body=json.dumps(result).encode())

    with _gateway(factory=answer) as server:
        transport = _transport(server)
        harness = JiuwenSwarmA2AHarness(
            transport, trust=EngineTrust.of(TrustLevel.LOCAL), clock=lambda: datetime.now(UTC)
        )
        envelope = DispatchEnvelope(
            dispatch_id="d1",
            goal="summarise the fixture",
            completion_criteria=("one paragraph",),
            context=(),
            tool_scope=(),
            budget=Budget(max_wall_seconds=20),
            deadline=None,
            stop_conditions=(),
            workspace=tmp_path,
            sensitivity=frozenset(),
        )
        result = asyncio.run(harness.run(envelope))
        assert len(server.requests) == 1
    assert result.report == "bounded answer"
    assert result.provenance.adapter == "jiuwenswarm-a2a"
