"""Opt-in live check of the JiuwenSwarm A2A transport against a real gateway (#807).

Never in PR CI: the ``live`` marker is excluded by ``addopts``. It needs a running gateway, so it
skips unless ``PPMA_A2A_LIVE_ENDPOINT`` names its JSON-RPC entry — for the pinned release's
defaults, ``http://127.0.0.1:19100/a2a``. ``PPMA_A2A_LIVE_TOKEN`` adds the bearer header.

The admission is pinned rather than configurable, because an unattested profile is what this
check exists to catch: the deployment must attest ``v0.2.7``, tools ``disabled`` or ``read-only``
(``PPMA_A2A_LIVE_TOOLS``, default ``read-only``) and no reasoning exposure. Plain ``http`` is
offered only to a loopback endpoint; the transport still refuses it for every remote host.

Trust is not hard-coded: a loopback gateway runs ``local``, and a remote one must name its level
in ``PPMA_A2A_LIVE_TRUST`` (``approved-cloud`` or ``cloud``), because attesting a remote backend
as local would let this check pass on a trust path no deployment would grant it.

``PPMA_A2A_LIVE_TIMEOUT`` (seconds, default 30) bounds one request; the dispatch budget adds
``DISPATCH_HEADROOM`` to it, so the socket deadline can expire first and the harness reports the
gateway's own timeout rather than a budget the request never had.

``PPMA_A2A_LIVE_RECORD=<dir>`` writes what the gateway actually served — its Agent Card and the
dispatch reply — so the fixtures the issue asks for are recorded from the wire, not from reading
the upstream source.
"""

import asyncio
import json
import math
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import JiuwenSwarmA2AHarness
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    PROTOCOL_VERSION,
    A2AEndpoint,
    A2AHttpTransport,
    DeploymentAttestation,
    ToolsProfile,
    fetch_agent_card,
    get_card_json,
)
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope, DispatchOutcome
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not os.environ.get("PPMA_A2A_LIVE_ENDPOINT"),
        reason="set PPMA_A2A_LIVE_ENDPOINT to a running JiuwenSwarm A2A gateway",
    ),
]

ENDPOINT = os.environ.get("PPMA_A2A_LIVE_ENDPOINT", "")
TOKEN = os.environ.get("PPMA_A2A_LIVE_TOKEN") or None
RECORD = os.environ.get("PPMA_A2A_LIVE_RECORD")
GOAL = "Reply with the single word: pong"
DISPATCH_HEADROOM = 30
"""Seconds the dispatch budget keeps over the request deadline: connect, TLS, thread start and
parsing happen outside the socket read, so the request must be able to expire first."""


def _timeout() -> float:
    """One request's wall limit, read when a test runs so a typo cannot fail collection."""
    raw = os.environ.get("PPMA_A2A_LIVE_TIMEOUT", "30")
    try:
        value = float(raw)
    except ValueError:
        raise pytest.UsageError(
            f"PPMA_A2A_LIVE_TIMEOUT must be a number of seconds, not {raw!r}"
        ) from None
    if not math.isfinite(value) or value <= 0:
        raise pytest.UsageError("PPMA_A2A_LIVE_TIMEOUT must be finite and positive")
    return value


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_a_non_finite_live_timeout_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("PPMA_A2A_LIVE_TIMEOUT", value)
    with pytest.raises(pytest.UsageError, match="finite and positive"):
        _timeout()


def _tools() -> ToolsProfile:
    """The profile the owner attests; anything else is refused rather than silently downgraded."""
    value = os.environ.get("PPMA_A2A_LIVE_TOOLS", "read-only")
    if value == "read-only":
        return "read-only"
    if value == "disabled":
        return "disabled"
    raise pytest.UsageError("PPMA_A2A_LIVE_TOOLS must be 'read-only' or 'disabled'")


def _trust(endpoint: A2AEndpoint) -> EngineTrust:
    """``local`` only for a loopback gateway; a remote one must be granted its level explicitly."""
    if endpoint.loopback:
        return EngineTrust.of(TrustLevel.LOCAL)
    raw = os.environ.get("PPMA_A2A_LIVE_TRUST", "")
    try:
        level = TrustLevel(raw)
    except ValueError:
        raise pytest.UsageError(
            "set PPMA_A2A_LIVE_TRUST to 'approved-cloud' or 'cloud' for a non-loopback gateway"
        ) from None
    if level is TrustLevel.LOCAL:
        raise pytest.UsageError("a non-loopback gateway cannot be attested local")
    return EngineTrust.of(level)


@pytest.fixture(scope="module")
def endpoint() -> A2AEndpoint:
    """The admitted endpoint; plain HTTP is offered only because the transport still refuses a
    remote one."""
    return A2AEndpoint.parse(ENDPOINT, allow_plain_http=True)


@pytest.fixture(scope="module")
def attestation() -> DeploymentAttestation:
    """The pinned profile this client was written against."""
    return DeploymentAttestation(version="v0.2.7", tools=_tools(), reasoning_exposed=False)


@pytest.fixture(scope="module")
def timeout() -> float:
    """One request's wall limit, so the dispatch budget can be set above it."""
    return _timeout()


def _record(name: str, served: object) -> None:
    """Write one served document where the owner asked, so it can be committed as a fixture."""
    if not RECORD:
        return
    target = Path(RECORD)
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    path.write_text(json.dumps(served, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[live] recorded {path}")


def test_the_gateway_serves_an_admittable_card(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation, timeout: float
) -> None:
    """The real card is admitted by the same rules the offline tests use hand-built cards for."""
    served: list[object] = []

    def get(where: A2AEndpoint, headers: Mapping[str, str], limit: float) -> object:
        card = get_card_json(where, headers, limit)
        served.append(card)
        return card

    card = fetch_agent_card(
        endpoint, attestation=attestation, token=TOKEN, timeout=timeout, get=get
    )
    print(f"[live] card: {card}")
    assert card.protocol_version == PROTOCOL_VERSION
    assert card.name
    assert served, "the probe must have made its GET"
    _record("jiuwenswarm-agent-card.json", served[0])


def test_a_dispatch_returns_a_bounded_answer(
    tmp_path: Path, endpoint: A2AEndpoint, attestation: DeploymentAttestation, timeout: float
) -> None:
    """One full harness round trip against the pinned release; the reply is the gateway's."""
    transport = A2AHttpTransport(endpoint, attestation=attestation, token=TOKEN, timeout=timeout)
    replies: list[object] = []

    async def recording(payload: Mapping[str, Any]) -> object:
        response = await transport(payload)
        replies.append(response)
        return response

    harness = JiuwenSwarmA2AHarness(recording, trust=_trust(endpoint))
    envelope = DispatchEnvelope(
        dispatch_id="live-807",
        goal=GOAL,
        completion_criteria=("one word",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=int(timeout) + DISPATCH_HEADROOM),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
        sensitivity=frozenset(),
    )
    started = datetime.now(UTC)
    result = asyncio.run(harness.run(envelope))
    print(f"[live] {result.outcome} in {datetime.now(UTC) - started}: {result.report!r}")

    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report.strip(), "a completed dispatch must carry the artifact's text"
    assert replies, "the dispatch must have answered"
    _record("jiuwenswarm-dispatch-reply.json", replies[0])
