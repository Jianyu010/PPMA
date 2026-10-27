"""``AgentConformance`` for the ``ask`` wrappers: ``RoutingAgent`` and ``ReplayAgent`` (#161).

The kit's rules are about the answer, so a wrapper must not change a rule the engine behind it
passes. ``RoutingAgent`` answers with the routed agent's provenance — the wrapper is not an
engine of its own — and ``ReplayAgent`` marks each answer ``record:`` (a live call inside a
record-mode take) or ``replay:`` (a cassette hit), so each suite states the marks its two probing
asks must carry.

``ReplayAgent`` in ``replay`` mode refuses a question it has no recording for, before the inner
agent is asked; that refusal is not a kit rule and is covered where the wrapper is tested.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import pytest

from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from tests.hyper_agent.conformance.factories import fake_agent_factory
from tests.hyper_agent.conformance.kit import (
    PROBE_TASK,
    AgentConformance,
    EngineScript,
    ScriptedAgentFactory,
)


def _routing_factory(script: EngineScript) -> RoutingAgent:
    """Route the probe task to the scripted fake engine, with the same one as the fallback."""
    inner = fake_agent_factory(script)
    return RoutingAgent({PROBE_TASK: inner}, default=inner)


class TestRoutingConformance(AgentConformance):
    """The kit against ``RoutingAgent`` over ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _routing_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The routed engine answers and names itself."""
        return ("fake", "fake")


def _replay_factory(directory: Path) -> ScriptedAgentFactory:
    """A record-mode ``ReplayAgent`` over ``FakeAgent``, one fresh cassette per agent."""

    def build(script: EngineScript) -> ReplayAgent:
        store = CassetteStore(directory / f"conformance-{uuid4().hex}.json", mode="record")
        return ReplayAgent(store, fake_agent_factory(script))

    return build


class TestReplayRecordConformance(AgentConformance):
    """The kit against ``ReplayAgent`` recording a ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self, tmp_path: Path) -> ScriptedAgentFactory:
        return _replay_factory(tmp_path)

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The first probe is a live call; the second, the same question, is a cassette hit."""
        return ("record:fake", "replay:fake")
