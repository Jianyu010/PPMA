"""``AgentConformance`` for ``FakeAgent`` (the deterministic, scripted stub).

``FakeAgent`` answers one scripted item per ``ask`` and never re-asks, has no engine clock, no
transport and no wall-clock budget, so the re-ask, failure-class and budget checks skip (with that
reason). Shape and honesty run: scripted JSON is validated, the shape fields are exclusive, and
its provenance/usage are honest.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.hyper_agent.conformance.kit import (
    PROBE_TASK,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)

_UNSUPPORTED = {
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


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _fake_item(script: EngineScript) -> Any:
    """The script form ``FakeAgent`` needs, or ``UnsupportedScript`` when it has none."""
    if script.behaviour in (
        EngineBehaviour.OK_JSON,
        EngineBehaviour.OK_TEXT,
        EngineBehaviour.OK_OPTION,
    ):
        return script.value
    if script.behaviour is EngineBehaviour.INVALID_TWICE:
        return [script.bad, script.bad]
    raise UnsupportedScript(_UNSUPPORTED[script.behaviour])


def _fake_factory(script: EngineScript) -> FakeAgent:
    return FakeAgent({PROBE_TASK: _fake_item(script)}, clock=_fixed_clock)


class TestFakeConformance(AgentConformance):
    """The ``ask``-port conformance suite against ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _fake_factory
