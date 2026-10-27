"""``AgentConformance`` for ``JiuwenSwarmAgent`` (the A2A engine adapter), offline.

The adapter takes its transport as a callable, so a script becomes a queue of A2A replies: one
``SendMessage`` in, one completed task out, on a fake transport that records every physical call.

Half the kit is expressible. The rest is not, and the reason is the adapter's own rule rather than
a gap in this test: an A2A submission is never resubmitted once it may have left PPMA, so a
timeout, a non-2xx reply and a dropped connection are **permanent** by design (``A2AEgressError``
stays permanent even when ``transient`` records a temporary cause), and the remote task reports
neither an output limit nor a spending cap. Those scripts raise ``UnsupportedScript`` with that
reason, so the skip names the deliberate difference instead of hiding it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.jiuwenswarm import JiuwenSwarmAgent
from tests.hyper_agent.conformance.kit import (
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)

_NEVER_RESUBMITTED = (
    "an A2A submission is never resubmitted once it may have left PPMA, so this failure is "
    "permanent by design, not transient"
)

_UNSUPPORTED = {
    EngineBehaviour.TIMEOUT: f"a timed-out A2A ask is ambiguous; {_NEVER_RESUBMITTED}",
    EngineBehaviour.HTTP_STATUS: f"a refused A2A ask is ambiguous; {_NEVER_RESUBMITTED}",
    EngineBehaviour.CONNECTION_DROPPED: f"a dropped A2A ask is ambiguous; {_NEVER_RESUBMITTED}",
    EngineBehaviour.SLOW: (
        f"an A2A ask that outlives its budget has still been sent; {_NEVER_RESUBMITTED}"
    ),
    EngineBehaviour.TRANSIENT_THEN_VALID: f"a second send would resubmit; {_NEVER_RESUBMITTED}",
    EngineBehaviour.BUDGET_EXHAUSTED: (
        "the remote A2A task reports no money or token cap, so it cannot say a cap was reached"
    ),
    EngineBehaviour.CUT_OFF_TWICE: (
        "the remote A2A task reports no finish reason or output limit, so a cut-off answer is "
        "not distinguishable from a complete one"
    ),
}


def _reply(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    """A completed A2A task carrying ``text`` as its one response artifact."""
    message = payload["params"]["message"]
    return {
        "jsonrpc": "2.0",
        "id": payload["id"],
        "result": {
            "task": {
                "id": f"task-{payload['id']}",
                "contextId": message["contextId"],
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"name": "response", "parts": [{"text": text}]}],
            }
        },
    }


class _ScriptedTransport:
    """One scripted A2A reply per physical call, in order; the last one repeats.

    Repeating the last reply is what lets one script answer two identical asks (R4 asks twice on
    one agent). How many calls a check allows is the kit's business: it asserts ``answer.calls``.
    """

    def __init__(self, texts: Sequence[str]) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self._texts = tuple(texts)

    async def __call__(self, payload: Mapping[str, Any]) -> object:
        index = min(len(self.calls), len(self._texts) - 1)
        self.calls.append(payload)
        return _reply(payload, self._texts[index])


def _as_text(value: Any) -> str:
    """The reply text a value travels as: a string verbatim, anything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value)


def _scripted_texts(script: EngineScript) -> tuple[str, ...]:
    """The A2A replies ``script`` asks for, or ``UnsupportedScript`` when it has none."""
    if script.behaviour in (
        EngineBehaviour.OK_JSON,
        EngineBehaviour.OK_TEXT,
        EngineBehaviour.OK_OPTION,
    ):
        return (_as_text(script.value),)
    if script.behaviour is EngineBehaviour.INVALID_THEN_VALID:
        return (_as_text(script.bad), _as_text(script.good))
    if script.behaviour is EngineBehaviour.INVALID_TWICE:
        return (_as_text(script.bad), _as_text(script.bad))
    if script.behaviour is EngineBehaviour.BAD_CONFIG:
        # The adapter refuses the unresolvable attachment before rendering, so this reply is
        # never asked for: the check would still fail if the adapter sent the request anyway.
        return (json.dumps({"verdict": "digest"}),)
    raise UnsupportedScript(_UNSUPPORTED[script.behaviour])


def _a2a_factory(script: EngineScript) -> JiuwenSwarmAgent:
    """A ``JiuwenSwarmAgent`` whose one ``ask`` follows ``script`` on a fake transport."""
    return JiuwenSwarmAgent(
        _ScriptedTransport(_scripted_texts(script)),
        clock=lambda: FIXED_TIME,
        model="swarm-model",
    )


class TestJiuwenSwarmConformance(AgentConformance):
    """The ``ask``-port conformance suite against the A2A engine adapter."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _a2a_factory
