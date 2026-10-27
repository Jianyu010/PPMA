"""Reference ``ScriptedAgentFactory``s shared by the conformance suites (#161).

``FakeAgent`` is the deterministic inner engine. The ``fake`` suite runs the kit over it
directly; the wrapper suites (``RoutingAgent``, ``ReplayAgent``) run the same adapter-neutral
kit over the same engine, so a wrapper is judged by what it forwards, not by a transport of its
own. A behaviour ``FakeAgent`` cannot express raises :class:`UnsupportedScript` with the reason.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.hyper_agent.conformance.kit import (
    PROBE_TASK,
    EngineBehaviour,
    EngineScript,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)

UNSUPPORTED = {
    EngineBehaviour.INVALID_THEN_VALID: (
        "FakeAgent returns one scripted answer per ask; it never re-asks"
    ),
    EngineBehaviour.TIMEOUT: "FakeAgent has no engine clock and cannot time out",
    EngineBehaviour.HTTP_STATUS: "FakeAgent has no transport, so it has no HTTP status",
    EngineBehaviour.CONNECTION_DROPPED: "FakeAgent has no transport, so no connection can drop",
    EngineBehaviour.SLOW: "FakeAgent has no wall-clock engine, so it cannot be slow",
    EngineBehaviour.BAD_CONFIG: (
        "FakeAgent resolves no attachments, so it has no config to get wrong"
    ),
    EngineBehaviour.BUDGET_EXHAUSTED: "FakeAgent spends nothing, so it has no cap to reach",
    EngineBehaviour.TRANSIENT_THEN_VALID: "FakeAgent has no transport to fail",
    EngineBehaviour.CUT_OFF_TWICE: "FakeAgent has no output limit to stop at",
}


def fake_item(script: EngineScript) -> Any:
    """The script form ``FakeAgent`` needs, or ``UnsupportedScript`` when it has none."""
    if script.behaviour in (
        EngineBehaviour.OK_JSON,
        EngineBehaviour.OK_TEXT,
        EngineBehaviour.OK_OPTION,
    ):
        return script.value
    if script.behaviour is EngineBehaviour.INVALID_TWICE:
        return [script.bad, script.bad]
    raise UnsupportedScript(UNSUPPORTED[script.behaviour])


def fake_agent_factory(script: EngineScript) -> FakeAgent:
    """A ``FakeAgent`` scripted by ``script``, with a fixed clock for stable provenance."""
    return FakeAgent({PROBE_TASK: fake_item(script)}, clock=lambda: FIXED_TIME)


__all__ = ["FIXED_TIME", "UNSUPPORTED", "fake_agent_factory", "fake_item"]
