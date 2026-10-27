"""``AgentConformance`` for the ``ask`` wrappers: routing, chain, replay, tally, the cap, money,
the pool, trust and the shadow (#161).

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

``MoneyAgent`` and ``ShadowAgent`` add no rule either. A kit ask carries no ``MoneyTerms`` — the
Core attaches them to the asks it pays for — so the money edge forwards it untouched, and the one
test below shows a paid ask still answers by R1 while its attempt is reserved. The shadow runs
with shadowing on for every probe: the caller's answer is the live engine's, whatever the
second engine does.

``CallPolicyAgent`` is the one wrapper the kit must not judge by R7: it exists to retry a
transient failure (ADR-0028 §6, "the call policy retries, never the adapter"), so its contract is
asserted directly below — one retry, and a permanent failure raised at once.

``ReplayAgent`` in ``replay`` mode refuses a question it has no recording for, before the inner
agent is asked; that refusal is not a kit rule and is covered where the wrapper is tested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.chain import ChainAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.money import REASK_RESERVE, MoneyAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.agents.shadow import ShadowAgent
from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent, TallyAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    EngineTrust,
    JsonShape,
    ModelProvenance,
    PermanentInferenceError,
    TransientInferenceError,
    TrustLevel,
    Usage,
)
from ppma.hyper_agent.ports.money import MoneyTerms
from ppma.hyper_agent.ports.shadow import ShadowPolicy, ShadowRecord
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


ATTEMPT_CEILING_MICRO_USD = 40_000
"""One attempt's declared ceiling; the kit asks nothing a reservation has to pay for."""


class _AdmittingLedger:
    """A ``MonetaryLedger`` that admits every attempt and writes down what it was asked to do.

    ``events`` is the shared order of what happened — a reservation, the engine's ask, and how the
    attempt ended — so a test can see that the edge reserves *before* egress and settles once.
    """

    def __init__(self) -> None:
        self.events: list[str] = []
        self.reserved: list[tuple[MoneyTerms, str, int]] = []
        self.settled: list[tuple[str, int]] = []
        self.unknown: list[str] = []
        self.unsent: list[str] = []

    async def reserve(
        self, terms: MoneyTerms, attempt_id: str, *, at: datetime, amount_micro_usd: int
    ) -> None:
        """Hold the attempt's ceiling."""
        self.events.append("reserve")
        self.reserved.append((terms, attempt_id, amount_micro_usd))

    async def settle(self, attempt_id: str, *, actual_micro_usd: int) -> None:
        """Replace the reservation with the cost the provider reported."""
        self.events.append("settle")
        self.settled.append((attempt_id, actual_micro_usd))

    async def mark_unknown(self, attempt_id: str) -> None:
        """Keep a reservation whose egress was not measured."""
        self.events.append("unknown")
        self.unknown.append(attempt_id)

    async def release_unsent(self, attempt_id: str) -> None:
        """Release an attempt proven never sent."""
        self.events.append("release")
        self.unsent.append(attempt_id)


class _RecordingEngine:
    """The scripted engine, noting in the ledger's log that an ask reached it."""

    def __init__(self, inner: Agent, ledger: _AdmittingLedger) -> None:
        self._inner = inner
        self._ledger = ledger

    @property
    def name(self) -> str:
        """The adapter id the wrapped engine reports."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Note the ask, then answer as the scripted engine does."""
        self._ledger.events.append("ask")
        return await self._inner.ask(request)


@dataclass
class _MoneyEdge:
    """The money edge and both halves it sits between, all observable (#161 F2, F5, F6)."""

    agent: MoneyAgent
    ledger: _AdmittingLedger
    inner: Agent


def _build_edge(script: EngineScript) -> _MoneyEdge:
    """A ``MoneyAgent`` over the scripted engine, sharing one log with its ledger."""
    ledger = _AdmittingLedger()
    inner = _RecordingEngine(fake_agent_factory(script), ledger)
    return _MoneyEdge(
        agent=MoneyAgent(
            inner,
            ledger,
            attempt_ceiling_micro_usd=ATTEMPT_CEILING_MICRO_USD,
            clock=lambda: FIXED_TIME,
        ),
        ledger=ledger,
        inner=inner,
    )


def _money_factory(script: EngineScript) -> MoneyAgent:
    """The scripted engine at the money edge; the kit asks with no terms, so nothing is paid."""
    return _build_edge(script).agent


class TestMoneyConformance(AgentConformance):
    """The kit against ``MoneyAgent`` over ``FakeAgent``.

    The Core attaches ``MoneyTerms`` to the asks it pays for, so the suite's terms-free asks are
    the pass-through the edge documents: what it judges there is the answer it forwards, rule by
    rule. The three tests below then watch the edge itself — a terms-free ask reaches no ledger, a
    paid one is reserved before it is sent, and an unreported cost is kept rather than refunded.
    Admission and refusal are tested where the money edge is (#157 B2).
    """

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _money_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The money edge answers nothing itself: the answer keeps the engine's mark."""
        return ("fake", "fake")


def _shadow_policy() -> ShadowPolicy:
    """Shadow every probe ask: with shadowing on, the caller's answer must not move."""
    return ShadowPolicy(
        tasks=frozenset({PROBE_TASK}), sample_rate=1.0, daily_cap_usd=1.0, per_ask_usd=0.01
    )


class _Records:
    """An in-memory ``ShadowLog``: a shadow must have somewhere to write, the kit never reads it."""

    def __init__(self) -> None:
        self.records: list[ShadowRecord] = []
        self.written = asyncio.Event()

    async def append(self, record: ShadowRecord) -> None:
        """Store the record, replacing one with the same id, and signal that it was written."""
        self.records = [kept for kept in self.records if kept.id != record.id]
        self.records.append(record)
        self.written.set()

    async def attach_outcome(self, record_id: str, outcome: Mapping[str, Any]) -> bool:
        """No outcome arrives during a conformance run."""
        return False

    async def attach_outcomes(self, correlation: str, outcome: Mapping[str, Any]) -> int:
        """No outcome arrives during a conformance run."""
        return 0

    async def recent(self, limit: int = 20) -> tuple[ShadowRecord, ...]:
        """The newest records first."""
        return tuple(reversed(self.records))[:limit]


SHADOW_ANSWER: dict[str, Any] = {"shadow": True}
"""What the second engine answers: not a valid answer to the kit's schema, and never the live one.

The two engines must be tellable apart, or a wrapper that returned (or raised) the shadow's result
instead of the live one would satisfy every rule the kit states. With this payload, a swap fails
R1's shape check before any assertion could pass by coincidence (F1).
"""


class _BlockedEngine:
    """A second engine whose ask waits until the test releases it, so the shadow can be observed."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self._answer = answer
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return "blocked"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Note the ask, signal that the shadow started, and wait to be released."""
        self.requests.append(request)
        self.started.set()
        await self.release.wait()
        return AskAnswer(
            text=None,
            json=self._answer,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="blocked", model=None, at=FIXED_TIME),
            usage=Usage(),
        )


def _shadowing_factory(script: EngineScript) -> ShadowAgent:
    """The scripted engine, each probe ask also asked of a different engine, off the live path."""
    return ShadowAgent(
        fake_agent_factory(script),
        fake_agent_factory(EngineScript.ok_json(SHADOW_ANSWER)),
        _Records(),
        policy=_shadow_policy(),
        clock=lambda: FIXED_TIME,
    )


class TestShadowConformance(AgentConformance):
    """The kit against ``ShadowAgent`` over ``FakeAgent``, with shadowing on for every ask.

    The second engine answers what the kit's schema refuses, so the suite fails if the caller ever
    receives the shadow's answer or its failure: what it judges is the live engine's own answer.
    Each probe ask starts a shadow, which the loop's close cancels exactly as shutdown does, so a
    shadow that never finishes cannot hide a change to the live answer either. Sampling, the cap
    and the records are tested where the shadow is (#160).
    """

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _shadowing_factory

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """Shadowing changes nothing the caller can see: the live engine's mark is the answer's."""
        return ("fake", "fake")


@pytest.mark.anyio
async def test_a_shadowed_ask_asks_the_second_engine_off_the_live_path() -> None:
    """F4: shadowing on means the second engine is asked — and the caller never waits for it."""
    second = _BlockedEngine(SHADOW_ANSWER)
    records = _Records()
    agent = ShadowAgent(
        fake_agent_factory(EngineScript.ok_json(VALID_JSON)),
        second,
        records,
        policy=_shadow_policy(),
        clock=lambda: FIXED_TIME,
    )
    try:
        answer = await asyncio.wait_for(agent.ask(_json_request()), timeout=5.0)
        assert answer.json == VALID_JSON, "the live answer comes back before the shadow answers"
        await asyncio.wait_for(second.started.wait(), timeout=5.0)
        assert second.requests, "the sampled question was asked of the second engine"
        assert second.requests[0].task == PROBE_TASK
        assert records.records == [], "nothing is recorded before the second engine answers"
        second.release.set()
        await asyncio.wait_for(records.written.wait(), timeout=5.0)
        record = records.records[0]
        assert record.s1 is not None, "the live side is recorded"
        assert record.s1.json == VALID_JSON, "as the answer the caller received"
        assert record.s2 is not None, "the record joins the shadow's answer"
        assert record.s2.json == SHADOW_ANSWER, "and it is the answer the second engine gave"
    finally:
        second.release.set()
        await agent.aclose()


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


def _terms() -> MoneyTerms:
    """The terms the Core attaches to one paid attempt of a dispatch."""
    return MoneyTerms(
        space="conformance-space",
        dispatch_id="conformance-dispatch",
        daily_ceiling_micro_usd=1_000_000,
        dispatch_ceiling_micro_usd=500_000,
        attempt_prefix="conformance",
    )


def test_a_terms_free_ask_reaches_no_ledger() -> None:
    """F2: an ask the Core did not put money on is forwarded, and never charged."""
    edge = _build_edge(EngineScript.ok_json(VALID_JSON))
    answer = asyncio.run(edge.agent.ask(_json_request()))
    assert answer.json == VALID_JSON
    assert edge.ledger.events == ["ask"], "the ledger sees nothing but the ask reach the engine"
    assert edge.ledger.reserved == [], "a terms-free ask reserves nothing"


def test_a_paid_ask_answers_by_the_same_rule() -> None:
    """R1 through the money edge: reserving an attempt changes the bookkeeping, not the answer."""
    edge = _build_edge(EngineScript.ok_json(VALID_JSON))
    answer = asyncio.run(edge.agent.ask(replace(_json_request(), money=_terms())))
    assert answer.json == VALID_JSON
    assert len(edge.ledger.reserved) == 1, "the attempt was reserved once"
    terms, attempt, amount = edge.ledger.reserved[0]
    assert terms == _terms(), "the reservation is the dispatch's own, not a copy of another"
    assert amount == ATTEMPT_CEILING_MICRO_USD * REASK_RESERVE, (
        "the reservation holds the attempt's ceiling for the one re-ask it may make"
    )
    assert edge.ledger.unknown == [attempt], (
        "FakeAgent reports no cost, so the reservation is kept, never refunded on a guess"
    )
    assert edge.ledger.settled == [], "an unreported cost is never settled at zero"
    assert edge.ledger.unsent == [], "and never released as if it had not been sent"


def test_the_attempt_is_reserved_before_it_is_sent() -> None:
    """F5: invariant 12 at the edge — the ledger holds the attempt before the engine sees it."""
    edge = _build_edge(EngineScript.ok_json(VALID_JSON))
    asyncio.run(edge.agent.ask(replace(_json_request(), money=_terms())))
    assert edge.ledger.events == ["reserve", "ask", "unknown"], (
        "the reservation comes first, then the ask, then what became of it"
    )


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
