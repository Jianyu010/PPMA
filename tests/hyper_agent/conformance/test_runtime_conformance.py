"""``AgentConformance`` for ``RuntimeAgent``: the configured engines behind one stable port (#161).

``RuntimeAgent`` is the agent the Core holds while the owner swaps providers: every ask goes to
the engine the main (or the System-1) slot names when the ask starts, and the answer is that
engine's own. So the kit's rules must hold through the slot, and the honesty check expects the
*slot's* mark, not ``runtime``: the runtime routes, it does not answer.

The slot's health breaker, the per-purpose chains and the System-1 fallback are the runtime's own
behaviour and are tested where they live; the suite below judges only the answer.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from tests.hyper_agent.conformance.factories import fake_agent_factory
from tests.hyper_agent.conformance.kit import (
    AgentConformance,
    EngineScript,
    ScriptedAgentFactory,
)


def _runtime_factory(script: EngineScript) -> RuntimeAgent:
    """One runtime whose main slot is the scripted engine; ``FakeAgent`` is the probe's answer."""
    runtime = RuntimeAgent()
    runtime.replace("main", fake_agent_factory(script))
    return runtime


class TestRuntimeConformance(AgentConformance):
    """The kit against ``RuntimeAgent`` routing to a ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _runtime_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The slot's engine answers and names itself; ``runtime`` is the port, not an engine."""
        return ("fake", "fake")
