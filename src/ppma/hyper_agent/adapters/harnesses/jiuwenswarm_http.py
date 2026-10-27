"""Pinned, bounded HTTP egress for the JiuwenSwarm A2A gateway (Issue #807).

This is the concrete transport behind ``JiuwenSwarmA2AHarness`` and ``JiuwenSwarmAgent``: the
``jiuwenswarm-a2a`` engine slot in ``bootstrap`` builds it lazily, and no test opens a
non-loopback socket. What it fixes in code, rather than in prose, is the set of admission rules
the plan (``docs/plans/2026-10-19-jiuwenswarm-a2a-integration.md``) requires before any request
may leave PPMA:

- **Endpoint policy.** Only ``https`` for a remote gateway; plain ``http`` is accepted only when
  every resolved address is loopback, which is how a local gateway listens by default. Embedded
  credentials, fragments, queries, zone ids and non-ASCII hosts are refused.
- **Pinned address.** The host is resolved once, every resolved address is classified, and the
  connection is made to that pinned address while TLS still verifies the *host name* (SNI and
  certificate, ``server_hostname``). A DNS answer that changes after admission cannot move the
  request to another address. Private, loopback (for a remote name), link-local, multicast and
  reserved answers are refused, as are NAT64, 6to4, Teredo and IPv4-mapped addresses that would
  reach an internal IPv4 destination, so the gateway cannot be rebound onto the metadata service
  or an unapproved internal host.
- **No redirects, bounded bytes and time.** One POST per dispatch; a 3xx is a refusal, never a
  second request to a ``Location`` host. The request and the response are held to a fixed cap,
  and a monotonic deadline stops a gateway that drips a body out one byte at a time.
- **Bearer auth.** An owner token is sent only as ``Authorization``; it never appears in an
  error, a log line or a URL.
- **Deployment attestation.** The transport refuses to exist unless the owner attests that the
  pinned gateway runs with tools disabled or read-only and does not expose reasoning as
  working state. This is an attestation, not remote proof; it exists so a deployment that
  cannot accept remote effects is never wired by accident.

The upstream release this client was written against is ``PINNED_VERSION``; the protocol
version it requires in the Agent Card is ``PROTOCOL_VERSION``.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import math
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from http.client import HTTPConnection, HTTPSConnection
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Any, Literal
from urllib.parse import urlsplit

from ppma.hyper_agent.ports.errors import PermanentInferenceError

PINNED_VERSION = "v0.2.7"
"""The JiuwenSwarm release whose A2A gateway shape this client was written against."""
PROTOCOL_VERSION = "1.0.0"
"""The A2A protocol version the pinned gateway advertises by default."""
AGENT_CARD_PATH = "/.well-known/agent-card.json"
MAX_REQUEST_BYTES = 16_384
MAX_RESPONSE_BYTES = 32_768
MAX_JSON_ESCAPE_FACTOR = 6
"""How much a byte can grow when it is re-encoded as JSON text: ``\\u001f`` is six characters.

The pinned gateway echoes the submitted message inside its reply's task history, so a reply's
body is at least as large as the request it answers. The read bound is therefore the request
size times this factor plus the fixed reply allowance, never the fixed allowance alone.
"""
MAX_ENDPOINT_CHARS = 2_048
MAX_ADDRESSES = 8
MAX_IN_FLIGHT_DISPATCHES = 8
"""Ceiling on dispatches whose worker has not finished; one that cannot start is refused."""

Resolver = Callable[[str, int], Iterable[str]]
"""``(host, port) -> addresses``; injectable so tests never touch a real resolver."""

ToolsProfile = Literal["disabled", "read-only", "enabled"]


class A2AEgressError(PermanentInferenceError):
    """Egress failed or was refused; the message never carries the endpoint, token or payload.

    ``status`` is the gateway's HTTP status when a reply was read, else ``None``.
    ``transient`` records that the cause looked temporary (429, 5xx, a timeout or a dropped
    connection) so an operator can tell rate limiting from a bad request. It is a diagnostic
    only: the class stays permanent, because the request may already have been accepted and is
    never replayed.
    """

    status: int | None = None
    transient: bool = False

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        transient: bool = False,
        calls: int = 1,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.transient = transient
        # One by default, and stated here rather than inherited: everything this class is raised
        # for happens after the request left PPMA or at a point where it may have. Only a refusal
        # proven pre-send reports 0, and `_refuse` is the only place that proves it.
        self.calls = calls


def _refuse(message: str) -> A2AEgressError:
    """A refusal proven to happen before any request left PPMA, so it reports no egress."""
    return A2AEgressError(message, calls=0)


def _default_resolve(host: str, port: int) -> tuple[str, ...]:
    """Resolve once, deduplicating addresses, so one admission pins one destination."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise _refuse("A2A endpoint host does not resolve") from exc
    addresses: list[str] = []
    for info in infos:
        address = info[4][0]
        if isinstance(address, str) and address not in addresses:
            addresses.append(address)
    if not addresses:
        raise _refuse("A2A endpoint host has no address")
    if len(addresses) > MAX_ADDRESSES:
        raise _refuse("A2A endpoint host resolves to too many addresses")
    return tuple(addresses)


def _is_loopback_address(address: str) -> bool:
    try:
        parsed = ip_address(address)
    except ValueError:
        return False
    # Mirror the public classifier: `IPv6Address.is_loopback` only consults the embedded IPv4
    # address on newer interpreters, so unwrap it explicitly and not by version.
    if isinstance(parsed, IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return parsed.is_loopback


_TRANSITION_NETWORKS = tuple(
    ip_network(network) for network in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")
)
"""Prefixes that carry an embedded IPv4 address and can reach it through a router."""


def _is_public_address(address: str) -> bool:
    """Only globally routable unicast qualifies; metadata and intranet ranges are refused.

    An IPv4-mapped or IPv4-embedded IPv6 address is classified by the address it carries, and
    the NAT64/6to4 transition prefixes are refused outright: on a host that routes them, they
    reach an IPv4 destination the plain IPv6 check would call public.
    """
    try:
        parsed = ip_address(address)
    except ValueError:
        return False
    if isinstance(parsed, IPv6Address):
        if parsed.ipv4_mapped is not None:
            return _is_public_address(str(parsed.ipv4_mapped))
        if parsed.sixtofour is not None or parsed.teredo is not None:
            return False
        if any(parsed in network for network in _TRANSITION_NETWORKS):
            return False
    return parsed.is_global and not (
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    )


@dataclass(frozen=True, slots=True)
class A2AEndpoint:
    """One admitted gateway endpoint and the address requests are pinned to."""

    url: str
    host: str
    port: int
    address: str
    loopback: bool

    @property
    def origin(self) -> str:
        """``scheme://host:port``, the only origin an Agent Card may name."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{urlsplit(self.url).scheme}://{host}:{self.port}"

    @classmethod
    def parse(
        cls,
        raw: str,
        *,
        resolve: Resolver = _default_resolve,
        allow_plain_http: bool = False,
    ) -> A2AEndpoint:
        """Admit ``raw`` or raise ``A2AEgressError``; never returns a partially checked URL.

        ``allow_plain_http`` exists for an owner who deliberately speaks plain HTTP to a
        *loopback* gateway; it can never admit plain HTTP to a remote host.
        """
        if not isinstance(raw, str) or not raw or len(raw) > MAX_ENDPOINT_CHARS:
            raise _refuse("A2A endpoint must be a bounded non-empty string")
        if not raw.isascii() or any(char.isspace() for char in raw):
            raise _refuse("A2A endpoint must be ASCII without whitespace")
        try:
            parts = urlsplit(raw)
            port = parts.port
        except ValueError as exc:
            raise _refuse("A2A endpoint is not a valid URL") from exc
        if parts.scheme not in {"http", "https"}:
            raise _refuse("A2A endpoint must be http(s)")
        if parts.username is not None or parts.password is not None:
            raise _refuse("A2A endpoint must not embed credentials")
        # The delimiter itself is refused: `urlsplit` reports an empty `?` or `#` as falsy, yet
        # both would still be carried into the request target.
        if "?" in raw or "#" in raw:
            raise _refuse("A2A endpoint must not carry a fragment or query")
        host = parts.hostname or ""
        if not host or "%" in host:
            raise _refuse("A2A endpoint needs a plain host name")
        if port is None:
            port = 443 if parts.scheme == "https" else 80
        if port == 0:
            raise _refuse("A2A endpoint port is invalid")
        try:
            addresses = tuple(resolve(host, port))
        except A2AEgressError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise _refuse("A2A endpoint host does not resolve") from exc
        if not addresses or len(addresses) > MAX_ADDRESSES:
            raise _refuse("A2A endpoint host has no usable address")
        loopback = all(_is_loopback_address(address) for address in addresses)
        if loopback:
            if parts.scheme == "http" and not allow_plain_http:
                raise _refuse("plain HTTP is only admitted for a loopback gateway when enabled")
        elif not all(_is_public_address(address) for address in addresses):
            raise _refuse("A2A endpoint resolves to a non-public address")
        elif parts.scheme != "https":
            raise _refuse("a remote A2A endpoint must use https")
        return cls(url=raw, host=host, port=port, address=addresses[0], loopback=loopback)


@dataclass(frozen=True, slots=True)
class DeploymentAttestation:
    """The owner's statement about the pinned gateway's enforced profile (never remote proof).

    ``version`` must be exactly ``PINNED_VERSION``: the request, reply and Agent Card shapes
    here were read off that release, so admitting another one would claim compatibility this
    client has not been written or tested for. ``tools`` must be ``disabled`` or ``read-only``:
    a remote agent that can take effects is outside what a text-only dispatch may authorize.
    ``reasoning_exposed`` mirrors ``A2A_SERVER_EXPOSE_REASONING``; the pinned gateway defaults
    it on, so the owner must turn it off before admission.
    """

    version: str
    tools: ToolsProfile
    reasoning_exposed: bool = True

    def admit(self) -> None:
        """Refuse a deployment whose enforced profile this client cannot accept."""
        if self.version != PINNED_VERSION:
            raise _refuse(f"A2A deployment version must be pinned to {PINNED_VERSION}")
        if self.tools not in ("disabled", "read-only"):
            raise _refuse("A2A deployment must run with tools disabled or read-only")
        if self.reasoning_exposed:
            raise _refuse("A2A deployment must not expose reasoning as working state")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Fail closed: a dispatch request must never forward its bearer token by redirect."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str | None = None,
    ) -> None:
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


class _PinnedHTTPConnection(HTTPConnection):
    """Connect to the admitted address, not to whatever DNS answers now."""

    def __init__(self, host: str, *, pinned: str, port: int | None = None, timeout: Any = None):
        super().__init__(host, port, timeout=timeout)
        self._pinned = pinned

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned, self.port), self.timeout)


class _PinnedHTTPSConnection(HTTPSConnection):
    """Connect to the admitted address while TLS still verifies the configured host name."""

    def __init__(
        self,
        host: str,
        *,
        pinned: str,
        port: int | None = None,
        timeout: Any = None,
        context: ssl.SSLContext | None = None,
    ):
        admitted = context or ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=admitted)
        self._pinned = pinned
        self._admitted_context = admitted

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned, self.port), self.timeout)
        self.sock = self._admitted_context.wrap_socket(self.sock, server_hostname=self.host)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    """``http://`` opens a connection pinned to ``address``."""

    def __init__(self, address: str) -> None:
        super().__init__()
        self._address = address

    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(partial(_PinnedHTTPConnection, pinned=self._address), req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """``https://`` opens a connection pinned to ``address`` with host-name verification."""

    def __init__(self, address: str) -> None:
        super().__init__()
        self._address = address

    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(partial(_PinnedHTTPSConnection, pinned=self._address), req)


def _opener(address: str) -> urllib.request.OpenerDirector:
    """One opener for one endpoint: pinned handlers, no redirects, no environment proxy."""
    return urllib.request.build_opener(
        _NoRedirect(),
        _PinnedHTTPHandler(address),
        _PinnedHTTPSHandler(address),
        urllib.request.ProxyHandler({}),
    )


def _read_json(
    opener: urllib.request.OpenerDirector,
    request: urllib.request.Request,
    timeout: float,
    limit: int = MAX_RESPONSE_BYTES,
) -> object:
    """One bounded read: a wall-clock deadline and a byte cap, over a single loop."""
    deadline = time.monotonic() + timeout
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # Release the open socket a refused 3xx or error response still carries.
        status = exc.code
        exc.close()
        raise A2AEgressError(
            f"A2A gateway refused the request (HTTP {status})",
            status=status,
            transient=status in {408, 425, 429} or status >= 500,
        ) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        raise A2AEgressError("A2A gateway could not be reached", transient=True) from exc
    # A socket timeout bounds one operation, not the whole body: `read()` keeps reading until it
    # has the byte count or end-of-stream, so a gateway that drips a byte just under the timeout
    # would hold it for hours. `read1` returns after a single receive, and the deadline is
    # checked before every one, so the whole body is bounded by the budget plus one receive.
    chunks: list[bytes] = []
    # One byte over the cap is requested on purpose: that byte is the overflow probe, and
    # keeping it in this loop means the deadline is checked before it like before every other
    # receive. A separate probe read would block on a stalled chunked body after the budget.
    remaining = limit + 1
    try:
        with response:
            while remaining:
                if time.monotonic() >= deadline:
                    # The request already left PPMA, so this is not a zero-call refusal.
                    raise A2AEgressError(
                        "A2A gateway response exceeded the time budget", transient=True
                    )
                chunk = response.read1(min(64 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
    except A2AEgressError:
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise A2AEgressError("A2A gateway could not be reached", transient=True) from exc
    body = b"".join(chunks)
    if len(body) > limit:
        raise A2AEgressError("A2A gateway response exceeds the allowed byte size")
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise A2AEgressError("A2A gateway response is not valid JSON") from None


def post_json(
    endpoint: A2AEndpoint,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
    max_response_bytes: int,
) -> object:
    """Default POST: one request to the pinned address, no redirect, bounded response."""
    request = urllib.request.Request(
        endpoint.url,
        data=body,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    return _read_json(_opener(endpoint.address), request, timeout, max_response_bytes)


def get_card_json(endpoint: A2AEndpoint, headers: Mapping[str, str], timeout: float) -> object:
    """Default GET of the pinned gateway's Agent Card from the same admitted origin."""
    request = urllib.request.Request(
        endpoint.origin + AGENT_CARD_PATH, headers=dict(headers), method="GET"
    )
    return _read_json(_opener(endpoint.address), request, timeout)


Post = Callable[[A2AEndpoint, Mapping[str, str], bytes, float, int], object]
"""``(endpoint, headers, body, timeout, max_response_bytes) -> parsed reply``."""
Get = Callable[[A2AEndpoint, Mapping[str, str], float], object]


def _admit_token(token: str | None) -> None:
    """A bearer token is one header value: no empty, non-ASCII or line-breaking text."""
    if token is not None and (not token or not token.isascii() or "\r" in token or "\n" in token):
        raise ValueError("A2A bearer token must be non-empty ASCII without line breaks")


def _admit_timeout(timeout: float, *, label: str) -> None:
    """Reject a deadline the socket layer cannot represent safely."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(f"{label} must be finite and positive")


def request_headers(token: str | None) -> dict[str, str]:
    """The one header policy every request to a gateway uses: dispatch, card, task lookup.

    The protocol version travels in ``A2A-Version``, not in the JSON body: the pinned deployment
    answers a request without it as A2A 0.3 and refuses it (`-32009`).
    """
    headers = {
        "A2A-Version": PROTOCOL_VERSION,
        "Accept": "application/json",
        "User-Agent": "ppma-jiuwenswarm-a2a/1",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


class InFlightCeiling:
    """How many egress workers one gateway may have on the wire at once (#807 review F7).

    A transport built per send would count nothing: every send would see an empty counter and
    the ceiling would never apply. The counter therefore lives here and is handed to whichever
    transport is built for the endpoint, so abandoned workers across sends are still bounded.
    """

    def __init__(self, limit: int = MAX_IN_FLIGHT_DISPATCHES) -> None:
        if limit <= 0:
            raise ValueError("A2A in-flight ceiling must be positive")
        self._limit = limit
        self._in_flight = 0
        self._gate = threading.Lock()

    def reserve(self) -> None:
        """Take one slot, refusing rather than piling up an unbounded worker."""
        with self._gate:
            if self._in_flight >= self._limit:
                raise _refuse("A2A egress already has the maximum number of requests in flight")
            self._in_flight += 1

    def release(self) -> None:
        """Return one slot; only a reserved one may be released."""
        with self._gate:
            self._in_flight -= 1


class LazyA2AHttpTransport:
    """Build one ``A2AHttpTransport`` on first use, so saving settings never resolves a host.

    Endpoint admission runs DNS, and a settings save must not do network work (a save can be a
    draft or a probe). The first dispatch resolves and pins the endpoint; every dispatch gets a
    fresh transport, so a later DNS answer is admitted again rather than inherited. The in-flight
    ceiling outlives those transports, so it counts every worker the endpoint has on the wire.

    ``token`` may be a callable: it is read in the worker thread right before a request, so a
    dispatch holds no credential between sends and an owner whose keychain is locked sends none.
    """

    def __init__(
        self,
        url: str,
        *,
        attestation: DeploymentAttestation,
        token: str | Callable[[], str | None] | None = None,
        allow_plain_http: bool = False,
        timeout: float = 30.0,
        max_request_bytes: int = MAX_REQUEST_BYTES,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        attestation.admit()
        _admit_timeout(timeout, label="A2A transport timeout")
        if max_request_bytes <= 0:
            raise ValueError("A2A transport request bound must be positive")
        if max_response_bytes <= 0:
            raise ValueError("A2A transport response bound must be positive")
        if token is not None and not callable(token):
            _admit_token(token)
        self._url = url
        self._attestation = attestation
        self._token = token
        self._allow_plain_http = allow_plain_http
        self._timeout = timeout
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._ceiling = InFlightCeiling()

    def _build(self) -> A2AHttpTransport:
        endpoint = A2AEndpoint.parse(self._url, allow_plain_http=self._allow_plain_http)
        token = self._token
        if callable(token):
            try:
                token = token()
            except Exception as exc:
                # An unreadable credential means nothing was sent; never send it unauthenticated.
                raise _refuse("A2A bearer token could not be read") from exc
            _admit_token(token)
        return A2AHttpTransport(
            endpoint,
            attestation=self._attestation,
            token=token,
            timeout=self._timeout,
            max_request_bytes=self._max_request_bytes,
            max_response_bytes=self._max_response_bytes,
            ceiling=self._ceiling,
        )

    async def __call__(self, payload: Mapping[str, Any]) -> object:
        """Resolve (off the loop) and send one request through the admitted endpoint."""
        try:
            transport = await asyncio.to_thread(self._build)
        except A2AEgressError:
            raise
        except Exception:
            # Admission failed before any request existed: a proven zero-egress refusal.
            raise _refuse("A2A endpoint could not be admitted") from None
        return await transport(payload)


class A2AHttpTransport:
    """One POST per dispatch to an admitted JiuwenSwarm gateway; never retries or redirects.

    Each dispatch gets its own daemon worker thread for the blocking POST, so nothing is shared
    to be starved: cancelling the awaiting coroutine (for example a harness wall-time kill)
    cannot recall a request already on the wire, and an abandoned request cannot queue behind,
    or delay, a later dispatch. It runs until its socket times out and then ends; a dispatch
    cancelled before its worker reaches its first statement sends nothing at all.

    ``InFlightCeiling`` bounds the workers that can exist at once; a transport built for every
    send shares the ceiling of the transport that built it (``LazyA2AHttpTransport``), so
    abandoned requests piling up across sends are refused unsent rather than starting an
    unbounded number of threads.
    """

    def __init__(
        self,
        endpoint: A2AEndpoint,
        *,
        attestation: DeploymentAttestation,
        token: str | None = None,
        timeout: float = 30.0,
        post: Post = post_json,
        max_request_bytes: int = MAX_REQUEST_BYTES,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        ceiling: InFlightCeiling | None = None,
    ) -> None:
        attestation.admit()
        _admit_timeout(timeout, label="A2A transport timeout")
        if max_request_bytes <= 0:
            raise ValueError("A2A transport request bound must be positive")
        if max_response_bytes <= 0:
            raise ValueError("A2A transport response bound must be positive")
        _admit_token(token)
        self._endpoint = endpoint
        self._token = token
        self._timeout = timeout
        self._post = post
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._ceiling = ceiling if ceiling is not None else InFlightCeiling()

    @property
    def endpoint(self) -> A2AEndpoint:
        """The admitted endpoint this transport may contact."""
        return self._endpoint

    async def __call__(self, payload: Mapping[str, Any]) -> object:
        """Send ``payload`` once; the harness decides what a failure means."""
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise _refuse("A2A request cannot be encoded") from None
        if len(body) > self._max_request_bytes:
            # A direct caller of this transport is still held to its stated byte budget.
            raise _refuse("A2A request exceeds allowed byte size")
        self._reserve()
        abandoned = threading.Event()
        loop = asyncio.get_running_loop()
        outcome: asyncio.Future[object] = loop.create_future()
        # A cancel that lands after the worker settled but before the await resumed would leave
        # a failure nobody raises; `_consume` marks it retrieved so asyncio logs no traceback
        # for a dispatch whose outcome was simply dropped.
        outcome.add_done_callback(self._consume)
        try:
            threading.Thread(
                target=self._deliver,
                args=(body, abandoned, loop, outcome),
                name="ppma-a2a-egress",
                daemon=True,
            ).start()
        except RuntimeError as exc:
            self._release()
            raise _refuse("A2A egress worker could not start") from exc
        try:
            return await outcome
        except asyncio.CancelledError:
            # The worker may already be on the wire; this only stops one that has not started.
            abandoned.set()
            raise

    def _reserve(self) -> None:
        """Take one in-flight slot, refusing rather than piling up an unbounded worker."""
        self._ceiling.reserve()

    def _release(self) -> None:
        self._ceiling.release()

    @staticmethod
    def _consume(outcome: asyncio.Future[object]) -> None:
        """Mark a settled failure as retrieved, whether or not anyone awaited it."""
        if not outcome.cancelled():
            outcome.exception()

    def _deliver(
        self,
        body: bytes,
        abandoned: threading.Event,
        loop: asyncio.AbstractEventLoop,
        outcome: asyncio.Future[object],
    ) -> None:
        """The blocking half of ``__call__``, on this dispatch's own worker."""
        try:
            try:
                result = self._send(body, abandoned)
            except BaseException as exc:  # handed to the awaiting coroutine, never swallowed
                self._settle(loop, outcome, error=exc)
            else:
                self._settle(loop, outcome, value=result)
        finally:
            self._release()

    def _send(self, body: bytes, abandoned: threading.Event) -> object:
        if abandoned.is_set():
            # The await was cancelled before this worker reached its first statement: send
            # nothing, so a dispatch PPMA has stopped waiting for does not still leave.
            return None
        return self._post(
            self._endpoint,
            request_headers(self._token),
            body,
            self._timeout,
            MAX_JSON_ESCAPE_FACTOR * len(body) + self._max_response_bytes,
        )

    @staticmethod
    def _settle(
        loop: asyncio.AbstractEventLoop,
        outcome: asyncio.Future[object],
        *,
        value: object = None,
        error: BaseException | None = None,
    ) -> None:
        """Hand a worker's result back to the loop, or drop it when nobody is waiting."""

        def apply() -> None:
            if outcome.done():
                return
            if error is not None:
                outcome.set_exception(error)
            else:
                outcome.set_result(value)

        # A closed loop means nothing is waiting for this dispatch any more.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(apply)


@dataclass(frozen=True, slots=True)
class AgentCard:
    """The admitted fields of a gateway Agent Card; never a place to trust the remote."""

    name: str
    version: str | None
    protocol_version: str | None
    url: str | None


def _card_urls(card: Mapping[str, Any]) -> list[str]:
    """Every URL a card names for its JSON-RPC service, in both documented shapes."""
    urls: list[str] = []
    single = card.get("url")
    if isinstance(single, str):
        urls.append(single)
    for key in ("supported_interfaces", "supportedInterfaces"):
        interfaces = card.get(key)
        if isinstance(interfaces, list):
            for interface in interfaces:
                if isinstance(interface, Mapping) and isinstance(interface.get("url"), str):
                    urls.append(interface["url"])
    return urls


def _card_protocol_versions(card: Mapping[str, Any]) -> list[str]:
    versions: list[str] = []
    for key in ("protocolVersion", "protocol_version"):
        value = card.get(key)
        if isinstance(value, str):
            versions.append(value)
    for key in ("supported_interfaces", "supportedInterfaces"):
        interfaces = card.get(key)
        if isinstance(interfaces, list):
            for interface in interfaces:
                if isinstance(interface, Mapping):
                    for version_key in ("protocolVersion", "protocol_version"):
                        value = interface.get(version_key)
                        if isinstance(value, str):
                            versions.append(value)
    return versions


def _same_origin(url: str, endpoint: A2AEndpoint) -> bool:
    """Exactly the admitted origin: same scheme, host and port, and no decoration of its own."""
    if "?" in url or "#" in url:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None or port == 0:
        return False
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return (
        parts.scheme == urlsplit(endpoint.url).scheme
        and (parts.hostname or "").lower() == endpoint.host.lower()
        and port == endpoint.port
    )


def read_agent_card(card: object, endpoint: A2AEndpoint) -> AgentCard:
    """Admit a card from the pinned gateway or refuse it; never follow a card-supplied host."""
    if not isinstance(card, Mapping):
        raise _refuse("A2A Agent Card is not an object")
    name = card.get("name")
    if not isinstance(name, str) or not name.strip():
        raise _refuse("A2A Agent Card has no name")
    urls = _card_urls(card)
    if not urls:
        raise _refuse("A2A Agent Card names no JSON-RPC endpoint")
    if any(not _same_origin(url, endpoint) for url in urls):
        raise _refuse("A2A Agent Card names another origin")
    versions = _card_protocol_versions(card)
    if not versions:
        raise _refuse("A2A Agent Card names no protocol version")
    if any(version != PROTOCOL_VERSION for version in versions):
        raise _refuse("A2A Agent Card names an unsupported protocol version")
    version = card.get("version")
    return AgentCard(
        name=name.strip(),
        version=version if isinstance(version, str) else None,
        protocol_version=versions[0] if versions else None,
        url=urls[0],
    )


def fetch_agent_card(
    endpoint: A2AEndpoint,
    *,
    attestation: DeploymentAttestation,
    token: str | None = None,
    timeout: float = 10.0,
    get: Get = get_card_json,
) -> AgentCard:
    """Read and admit the pinned gateway's Agent Card; no dispatch and no user context."""
    attestation.admit()
    _admit_timeout(timeout, label="A2A Agent Card timeout")
    _admit_token(token)
    card = get(endpoint, request_headers(token), timeout)
    try:
        return read_agent_card(card, endpoint)
    except A2AEgressError as exc:
        # The GET already reached the gateway, so a refused card is not a zero-egress refusal.
        exc.calls = 1
        raise
