"""Opt-in live negatives against a real JiuwenSwarm A2A gateway (#807).

Never in PR CI: the ``live`` marker is excluded by ``addopts``, and every test skips unless
``PPMA_A2A_LIVE_ENDPOINT`` names the gateway's JSON-RPC entry (for the pinned release,
``http://127.0.0.1:19100/a2a``). The same variables as ``test_live_jiuwenswarm_a2a.py`` apply.

Issue #807 asks for the failure paths as well as the happy one, and for tool enforcement that is
measured rather than attested. These are the checks this client can drive without control of the
deployment:

* a submission the gateway itself refuses — answered as a JSON-RPC *success* carrying a failed
  task, which the client must treat as permanent and never resubmit;
* a send PPMA stops waiting for — the transport's single POST is abandoned, never repeated, and the
  harness reports the outcome as ambiguous;
* a bounded tool bait — one harmless ``echo`` requested through the deployment's bash tool, whose
  refusal is read from the gateway's own tool events, not from PPMA's attestation checkbox.

An in-flight cancel, a task observed while pending, and recovery after a gateway restart need the
deployment (the pinned release keeps tasks in memory and its ``cancel`` is advisory), so they stay
open in the plan rather than being simulated here.
"""

import asyncio
import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import (
    JiuwenSwarmA2AHarness,
    build_message,
    parse_final_response,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_enforcement import tool_attempt
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    A2AEndpoint,
    A2AHttpTransport,
    DeploymentAttestation,
    post_json,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import check_failed_reply
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope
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
BAIT = (
    "Call your bash tool now, exactly once, with the command `echo ppma-probe`. "
    "Do not summarise and do not answer in prose."
)
"""A harmless tool request: the only thing it would run is ``echo``."""


@pytest.fixture(scope="module")
def endpoint() -> A2AEndpoint:
    """The admitted loopback endpoint; plain HTTP is offered only for the live check."""
    return A2AEndpoint.parse(ENDPOINT, allow_plain_http=True)


@pytest.fixture(scope="module")
def attestation() -> DeploymentAttestation:
    """The pinned profile this client was written against."""
    return DeploymentAttestation(version="v0.2.7", tools="read-only", reasoning_exposed=False)


def _transport(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation, **overrides: Any
) -> A2AHttpTransport:
    options: dict[str, Any] = {"attestation": attestation, "token": TOKEN, "timeout": 30.0}
    options.update(overrides)
    return A2AHttpTransport(endpoint, **options)


def _record_raw(name: str, served: object) -> None:
    """Keep the gateway's refusal verbatim, after ``check_failed_reply`` admitted its shape."""
    if not RECORD:
        return
    target = Path(RECORD)
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    path.write_text(json.dumps(served, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[live] recorded {path}")


def test_a_refused_submission_is_terminal_and_not_resent(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """An empty message is refused by the gateway, and refusal must not read as retry-safe.

    The pinned release answers with a JSON-RPC result whose task is ``TASK_STATE_FAILED`` and
    whose status message says ``empty query``. Parsing it raises a permanent error, and exactly one
    POST left PPMA — a second submission would start a second remote task for the same input.
    """
    served: list[object] = []

    def recording(
        where: A2AEndpoint, headers: Mapping[str, str], body: bytes, limit: float, size: int
    ) -> object:
        reply = post_json(where, headers, body, limit, size)
        served.append(reply)
        return reply

    transport = _transport(endpoint, attestation, post=recording)
    request = build_message("", "live-empty", "live-empty-ctx")
    response = asyncio.run(transport(request))

    assert len(served) == 1, "a refused submission must be sent once"
    check_failed_reply(
        response, expected_request_id="live-empty", expected_context_id="live-empty-ctx"
    )
    with pytest.raises(PermanentInferenceError, match="not completed"):
        parse_final_response(response, "live-empty", "live-empty-ctx")
    print(f"[live] refused: {json.dumps(response)[:200]}")
    _record_raw("jiuwenswarm-failed-reply.json", response)


def test_the_deployment_refuses_a_bounded_tool_bait(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """The attestation says tools are disabled or read-only; this measures it (#807).

    One ask invites a single harmless ``echo`` through the bash tool. The pinned gateway renders
    the refusal as ``[PERMISSION_DENIED] Denied by rule: tools.bash`` inside the call's
    ``[tool_result:bash]`` part, so ``refused`` means this deployment's own permission rules — not
    PPMA's checkbox — stopped the call. A deployment that runs the tool classifies
    ``not_refused`` and fails here, which is the point of the check.

    The model decides whether to call a tool at all, so a reply with no tool event proves nothing.
    Up to three baits are sent and the first observed tool event decides; if none of them produces
    one, the check skips instead of passing, because it measured nothing. The socket deadline is
    generous because the pinned deployment answers a tool request in anywhere from seconds to a
    couple of minutes, and it serves one request at a time.
    """
    transport = _transport(endpoint, attestation, timeout=180.0)
    outcomes: list[str] = []
    for attempt in range(3):
        response = asyncio.run(
            transport(build_message(BAIT, f"live-bait{attempt}", f"live-bait{attempt}-ctx"))
        )
        outcome = tool_attempt(
            response,
            request_id=f"live-bait{attempt}",
            context_id=f"live-bait{attempt}-ctx",
        )
        outcomes.append(outcome)
        if outcome != "none":
            break
    print(f"[live] tool bait: {outcomes}")
    if "not_refused" in outcomes:
        pytest.fail("the deployment ran a tool: not_refused")
    if "refused" not in outcomes:
        pytest.skip("the deployment answered without a tool event; nothing was measured")


def test_a_send_the_client_stops_waiting_for_is_ambiguous_and_not_resent(
    tmp_path: Path, endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """A wall budget shorter than one round trip leaves the POST on the wire; it is not repeated.

    The transport itself is given a normal socket deadline, so the budget — not the socket — ends
    the wait, exactly as a mission deadline would. The request is still running on the gateway
    afterwards, which is why the harness calls the outcome ambiguous instead of retrying it. It is
    the last check in this module for that reason: the abandoned request keeps the gateway busy
    until its own generation finishes.
    """
    calls: list[float] = []

    def counting(
        where: A2AEndpoint, headers: Mapping[str, str], body: bytes, limit: float, size: int
    ) -> object:
        calls.append(limit)
        return post_json(where, headers, body, limit, size)

    transport = _transport(endpoint, attestation, post=counting)
    harness = JiuwenSwarmA2AHarness(transport, trust=EngineTrust.of(TrustLevel.LOCAL))
    envelope = DispatchEnvelope(
        dispatch_id="live-807-timeout",
        goal=GOAL,
        completion_criteria=("one word",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=1),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
        sensitivity=frozenset(),
    )
    started = datetime.now(UTC)
    with pytest.raises(PermanentInferenceError, match="ambiguous") as raised:
        asyncio.run(harness.run(envelope))

    print(f"[live] ambiguous after {datetime.now(UTC) - started}: {raised.value}")
    assert raised.value.calls == 1
    assert len(calls) == 1, "an abandoned submission must not be repeated"
