"""``AgentConformance`` for the ``ask`` wrappers: routing, chain, replay, tally and the cap (#161).

The kit's rules are about the answer, so a wrapper must not change a rule the engine behind it
passes. ``RoutingAgent`` answers with the routed agent's provenance — the wrapper is not an
engine of its own — and ``ReplayAgent`` marks each answer ``record:`` (a live call inside a
record-mode take) or ``replay:`` (a cassette hit), so each suite states the marks its two probing
asks must carry.

``ChainAgent`` with one engine answers exactly what that engine answers: an available first
engine is the whole chain, and falling through is exercised where the chain is tested (#156).

``TallyAgent`` and ``CappedAgent`` change no answer either: the tally counts it and the cap
admits the attempt, so the same suite runs over both. ``CappedAgent`` also answers R6 for real —
a take whose cap is spent raises ``BudgetExhaustedError`` without asking the engine, which the
scripted engine alone cannot express.

``CallPolicyAgent`` is the one wrapper the kit must not judge by R7: it exists to retry a
transient failure (ADR-0028 §6, "the call policy retries, never the adapter"), so its contract is
asserted directly below — one retry, and a permanent failure raised at once.

``ReplayAgent`` in ``replay`` mode refuses a question it has no recording for, before the inner
agent is asked; that refusal is not a kit rule and is covered where the wrapper is tested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.chain import ChainAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent, TallyAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports import (
    Agent,
    AskRequest,
    BudgetExhaustedError,
    EngineTrust,
    JsonShape,
    PermanentInferenceError,
    TransientInferenceError,
    TrustLevel,
)
from tests.hyper_agent.conformance.factories import FIXED_TIME, fake_agent_factory
from tests.hyper_agent.conformance.kit import (
    PROBE_TASK,
    SCHEMA,
    VALID_JSON,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
)

GENEROUS_CAP = 100
"""A cap the suite's two asks cannot reach, so the wrapper is judged on the answer alone."""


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


def _chain_factory(script: EngineScript) -> ChainAgent:
    """The scripted engine alone in a chain: a chain adds no rule the engine does not pass."""
    return ChainAgent([fake_agent_factory(script)])


class TestChainConformance(AgentConformance):
    """The kit against ``ChainAgent`` over ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _chain_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The chained engine answers and names itself; the chain is not an engine."""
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


def _tally_factory(script: EngineScript) -> TallyAgent:
    """Count the scripted engine's answers; a tally changes no request and no answer."""
    return TallyAgent(fake_agent_factory(script), clock=lambda: FIXED_TIME)


class TestTallyConformance(AgentConformance):
    """The kit against ``TallyAgent`` over ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _tally_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """A live answer keeps the engine's own mark; the tally only counts it."""
        return ("fake", "fake")


def _capped_factory(script: EngineScript) -> CappedAgent:
    """The scripted engine under a cap, except for R6, which is the cap's own refusal.

    ``FakeAgent`` spends nothing, so its script cannot report a reached cap; a spent
    ``CallCap`` is how this wrapper reaches ``BudgetExhaustedError``.
    """
    if script.behaviour is EngineBehaviour.BUDGET_EXHAUSTED:
        return CappedAgent(fake_agent_factory(EngineScript.ok_json(VALID_JSON)), CallCap(0))
    return CappedAgent(fake_agent_factory(script), CallCap(GENEROUS_CAP))


class TestCappedConformance(AgentConformance):
    """The kit against ``CappedAgent`` over ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _capped_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The capped engine answers and names itself."""
        return ("fake", "fake")


def _cleared_factory(script: EngineScript) -> ClearedAgent:
    """The scripted engine behind a trust check that clears every label (``local``)."""
    return ClearedAgent(fake_agent_factory(script), EngineTrust.of(TrustLevel.LOCAL))


class TestClearedConformance(AgentConformance):
    """The kit against ``ClearedAgent`` over ``FakeAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _cleared_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The trust check is not an engine: the answer keeps the wrapped engine's mark."""
        return ("fake", "fake")


def _pooled_factory(script: EngineScript) -> PooledAgent:
    """The scripted engine behind the service-class pool, with room for both probe asks."""
    return PooledAgent(fake_agent_factory(script))


class TestPooledConformance(AgentConformance):
    """The kit against ``PooledAgent`` over ``FakeAgent``.

    Sequentially the probe asks always find a slot, so the suite judges the answer; the pool's
    own queueing and its deadline refusal are tested where the pool is (#154).
    """

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _pooled_factory


def _json_request() -> AskRequest:
    """One probe ask whose answer must be the scripted JSON."""
    return AskRequest(
        task=PROBE_TASK,
        instructions="conformance-test",
        question="classify this",
        shape=JsonShape(SCHEMA),
    )


def test_a_spent_cap_refuses_without_asking_the_engine() -> None:
    """R6 at the wrapper: an attempt the cap refuses is never sent to the engine."""
    inner = fake_agent_factory(EngineScript.ok_json(VALID_JSON))
    capped = CappedAgent(inner, CallCap(0))
    with pytest.raises(BudgetExhaustedError, match="cap of 0"):
        asyncio.run(capped.ask(_json_request()))
    assert inner.requests == [], "the capped attempt must not reach the engine"


async def _no_wait(_seconds: float) -> None:
    """The retry's backoff without the wall-clock wait."""


def _policy(inner: Agent) -> CallPolicyAgent:
    """A two-attempt policy with no backoff, over ``inner``."""
    return CallPolicyAgent(
        inner,
        clock=lambda: FIXED_TIME,
        policy=CallPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0),
        sleep=_no_wait,
    )


def test_the_call_policy_retries_a_transient_failure_once() -> None:
    """R7's owner: one transient failure is retried, and the answer counts both calls."""
    inner = FakeAgent(
        {PROBE_TASK: [lambda _request: TransientInferenceError("tunnel dropped"), VALID_JSON]},
        clock=lambda: FIXED_TIME,
    )
    answer = asyncio.run(_policy(inner).ask(_json_request()))
    assert answer.json == VALID_JSON
    assert len(inner.requests) == 2, "the policy, not the adapter, made the second call"
    assert answer.calls == 2, "the answer counts the failed attempt it replaced"


def test_the_call_policy_raises_a_permanent_failure_without_a_retry() -> None:
    """A permanent failure is not a retry candidate: the engine is asked exactly once."""
    inner = FakeAgent(
        {PROBE_TASK: [lambda _request: PermanentInferenceError("malformed output"), VALID_JSON]},
        clock=lambda: FIXED_TIME,
    )
    with pytest.raises(PermanentInferenceError):
        asyncio.run(_policy(inner).ask(_json_request()))
    assert len(inner.requests) == 1
