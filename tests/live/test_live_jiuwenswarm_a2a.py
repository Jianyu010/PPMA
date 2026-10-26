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

``PPMA_A2A_LIVE_TIMEOUT`` (seconds, default 120) bounds one request; the dispatch budget adds
``DISPATCH_HEADROOM`` to it, so the socket deadline can expire first and the harness reports the
gateway's own timeout rather than a budget the request never had. The 2026-10-26 re-run needed more
than the previous 30 s default: the pinned gateway answered the same one-word ask in anything from
seconds to over two minutes, and a 30 s deadline turned that into an ambiguous dispatch.

``PPMA_A2A_LIVE_RECORD=<dir>`` writes separately named ``*-synthetic.json``
allowlisted projections of the validated card and completed reply, without overwriting
the historic raw-wire fixtures. It never persists raw task history, status messages,
working-state/tool traces, remote IDs or arbitrary response text (#807).
"""

import asyncio
import json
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
    _admit_timeout,
    fetch_agent_card,
    get_card_json,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import (
    project_card,
    project_completed_reply,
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
    raw = os.environ.get("PPMA_A2A_LIVE_TIMEOUT", "120")
    try:
        value = float(raw)
    except ValueError:
        raise pytest.UsageError(
            f"PPMA_A2A_LIVE_TIMEOUT must be a number of seconds, not {raw!r}"
        ) from None
    try:
        _admit_timeout(value, label="PPMA_A2A_LIVE_TIMEOUT")
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from None
    return value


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


def _record(
    name: str,
    served: object,
    *,
    endpoint_url: str | None = None,
    validated_report: str | None = None,
    expected_request_id: str | None = None,
    expected_context_id: str | None = None,
) -> None:
    """Persist only a known synthetic projection; unknown shapes fail closed."""
    if not RECORD:
        return
    if name == "jiuwenswarm-agent-card-synthetic.json" and endpoint_url is not None:
        safe = project_card(served, endpoint_url=endpoint_url)
    elif (
        name == "jiuwenswarm-dispatch-reply-synthetic.json"
        and validated_report is not None
        and expected_request_id is not None
        and expected_context_id is not None
    ):
        safe = project_completed_reply(
            served,
            validated_report=validated_report,
            expected_request_id=expected_request_id,
            expected_context_id=expected_context_id,
        )
    else:
        raise ValueError("unsupported A2A live fixture recording request")
    target = Path(RECORD)
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    path.write_text(json.dumps(safe, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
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
    print(f"[live] admitted Agent Card protocol {card.protocol_version}")
    assert card.protocol_version == PROTOCOL_VERSION
    assert card.name
    assert served, "the probe must have made its GET"
    _record("jiuwenswarm-agent-card-synthetic.json", served[0], endpoint_url=endpoint.url)


def test_a_dispatch_returns_a_bounded_answer(
    tmp_path: Path, endpoint: A2AEndpoint, attestation: DeploymentAttestation, timeout: float
) -> None:
    """One full harness round trip against the pinned release; the reply is the gateway's."""
    transport = A2AHttpTransport(endpoint, attestation=attestation, token=TOKEN, timeout=timeout)
    replies: list[object] = []
    requests: list[tuple[str, str]] = []

    async def recording(payload: Mapping[str, Any]) -> object:
        params = payload.get("params")
        message = params.get("message") if isinstance(params, Mapping) else None
        request_id = payload.get("id")
        context_id = message.get("contextId") if isinstance(message, Mapping) else None
        if not isinstance(request_id, str) or not isinstance(context_id, str):
            raise ValueError("invalid A2A live request identity")
        requests.append((request_id, context_id))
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
    print(f"[live] {result.outcome} in {datetime.now(UTC) - started}")

    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report.strip(), "a completed dispatch must carry the artifact's text"
    assert len(replies) == 1, "the dispatch must have answered once"
    assert len(requests) == 1, "the dispatch must have submitted once"
    _record(
        "jiuwenswarm-dispatch-reply-synthetic.json",
        replies[0],
        validated_report=result.report,
        expected_request_id=requests[0][0],
        expected_context_id=requests[0][1],
    )
