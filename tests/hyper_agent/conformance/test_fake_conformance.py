"""``AgentConformance`` for ``FakeAgent`` (the deterministic, scripted stub).

``FakeAgent`` answers one scripted item per ``ask`` and never re-asks, has no engine clock, no
transport and no wall-clock budget, so the re-ask, failure-class and budget checks skip (with that
reason). Shape and honesty run: scripted JSON is validated, the shape fields are exclusive, and
its provenance/usage are honest.
"""

from __future__ import annotations

import pytest

from tests.hyper_agent.conformance.factories import fake_agent_factory
from tests.hyper_agent.conformance.kit import AgentConformance, ScriptedAgentFactory


class TestFakeConformance(AgentConformance):
    """The ``ask``-port conformance suite against ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return fake_agent_factory
