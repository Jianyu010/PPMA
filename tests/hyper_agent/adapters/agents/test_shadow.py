"""Tests for ``ShadowAgent``: a sampled S2 shadow never changes the live answer (#160)."""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents.shadow import ShadowAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    ContextBlock,
    ModelProvenance,
    TextShape,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.shadow import ShadowPolicy, ShadowRecord, question_id

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
GATE = "ingest.gate"


def _policy(**overrides: Any) -> ShadowPolicy:
    values: dict[str, Any] = {
        "tasks": frozenset({GATE}),
        "sample_rate": 1.0,
        "daily_cap_usd": 10.0,
        "per_ask_usd": 0.05,
    }
    values.update(overrides)
    return ShadowPolicy(**values)


def _request(
    *, task: str = GATE, question: str = "q", correlation: str | None = None
) -> AskRequest:
    return AskRequest(
        task=task,
        instructions="instructions",
        question=question,
        shape=TextShape(),
        correlation=correlation,
    )


def _answer(text: str, *, cost: float = 0.0, known: bool = True) -> AskAnswer:
    return AskAnswer(
        text=text,
        json=None,
        options=None,
        calibrated=False,
        provenance=ModelProvenance(adapter="engine", model=None, at=NOW),
        usage=Usage(cost_usd=cost, cost_known=known),
    )


class _Engine:
    """An engine that answers ``text``, reports ``cost``, or raises ``failure``."""

    def __init__(
        self,
        text: str = "live",
        *,
        cost: float = 0.0,
        known: bool = True,
        failure: BaseException | None = None,
    ) -> None:
        self._text = text
        self._cost = cost
        self._known = known
        self._failure = failure
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return "engine"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Record the ask, then answer or fail."""
        self.requests.append(request)
        if self._failure is not None:
            raise self._failure
        return _answer(self._text, cost=self._cost, known=self._known)


class _Blocked:
    """A shadow engine whose asks wait until the test releases them."""

    def __init__(self, text: str = "shadow") -> None:
        self._text = text
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return "blocked"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Signal that the shadow started, then wait to be released."""
        self.requests.append(request)
        self.started.set()
        await self.release.wait()
        return _answer(self._text)


class _Log:
    """An in-memory ``ShadowLog`` that can fail."""

    def __init__(self) -> None:
        self.records: list[ShadowRecord] = []
        self.fail = False
        self.outcomes: dict[str, Mapping[str, Any]] = {}

    async def append(self, record: ShadowRecord) -> None:
        """Store the record, or fail."""
        if self.fail:
            raise RuntimeError("the record store is down")
        self.records.append(record)

    async def attach_outcome(self, record_id: str, outcome: Mapping[str, Any]) -> bool:
        """Join an outcome to a recorded question."""
        if not any(record.id == record_id for record in self.records):
            return False
        self.outcomes[record_id] = outcome
        return True

    async def attach_outcomes(self, correlation: str, outcome: Mapping[str, Any]) -> int:
        """Join an outcome to every question of one decision."""
        matched = [r for r in self.records if r.correlation == correlation]
        for record in matched:
            self.outcomes[record.id] = outcome
        return len(matched)

    async def recent(self, limit: int = 20) -> tuple[ShadowRecord, ...]:
        """The newest records first."""
        return tuple(reversed(self.records))[:limit]


@pytest.mark.anyio
async def test_a_task_the_owner_did_not_opt_into_is_never_shadowed() -> None:
    shadow = _Engine("shadow")
    log = _Log()
    agent = ShadowAgent(_Engine(), shadow, log, policy=_policy(), clock=lambda: NOW)
    await agent.ask(_request(task="ingest.extract"))
    await agent.aclose()
    assert shadow.requests == [], "only the tasks the owner named are shadowed"
    assert log.records == []


@pytest.mark.anyio
async def test_the_live_answer_is_returned_before_the_shadow_answers() -> None:
    blocked = _Blocked()
    agent = ShadowAgent(_Engine(), blocked, _Log(), policy=_policy(), clock=lambda: NOW)
    answer = await agent.ask(_request())
    await asyncio.wait_for(blocked.started.wait(), 1)
    assert answer.text == "live", "the live answer waited for the shadow"
    blocked.release.set()
    await agent.aclose()


@pytest.mark.anyio
async def test_the_record_joins_the_s1_and_s2_answers() -> None:
    log = _Log()
    agent = ShadowAgent(
        _Engine("live"), _Engine("shadow"), log, policy=_policy(), clock=lambda: NOW
    )
    await agent.ask(_request())
    await agent.aclose()
    (record,) = log.records
    assert record.task == GATE
    assert record.s1 is not None
    assert record.s1.text == "live"
    assert record.s2 is not None
    assert record.s2.text == "shadow"
    assert record.id == question_id(_request()), "the record is keyed by the question"


@pytest.mark.anyio
async def test_a_failing_shadow_is_recorded_and_never_raised() -> None:
    log = _Log()
    failure = TransientInferenceError("the model timed out")
    agent = ShadowAgent(
        _Engine(), _Engine("shadow", failure=failure), log, policy=_policy(), clock=lambda: NOW
    )
    answer = await agent.ask(_request())
    await agent.aclose()
    assert answer.text == "live"
    (record,) = log.records
    assert record.s2 is not None
    assert record.s2.failure == "TransientInferenceError"
    assert record.s2.text is None


@pytest.mark.anyio
async def test_the_shadow_spends_its_own_budget_not_the_live_asks() -> None:
    shadow = _Engine("shadow")
    agent = ShadowAgent(_Engine(), shadow, _Log(), policy=_policy(), clock=lambda: NOW)
    await agent.ask(_request())
    await agent.aclose()
    (request,) = shadow.requests
    assert request.budget.max_cost_usd is None, "a wire cap a live engine would refuse (#1770 F1)"
    assert request.budget.max_seconds == pytest.approx(120.0)
    assert request.deadline is not None
    assert request.money is None, "a shadow never reserves against the Core's ledger"
    assert request.sensitivity == _request().sensitivity, "trust sees the same labels"


@pytest.mark.anyio
async def test_a_live_engine_that_refuses_an_unverifiable_cap_still_answers_the_shadow() -> None:
    """#1770 F1: the cap is the shadow's bookkeeping, never a wire ceiling a live engine refuses."""

    class _Strict(_Engine):
        async def ask(self, request: AskRequest) -> AskAnswer:
            refuse_unverified_hard_cost(request, bounded_attempt=False)
            return await super().ask(request)

    log = _Log()
    agent = ShadowAgent(_Engine(), _Strict("shadow"), log, policy=_policy(), clock=lambda: NOW)
    await agent.ask(_request())
    await agent.aclose()
    (record,) = log.records
    assert record.s2 is not None
    assert record.s2.failure is None, "the shadow reached the engine instead of being refused"
    assert record.s2.text == "shadow"


@pytest.mark.anyio
async def test_the_same_question_is_sampled_the_same_way() -> None:
    first, second = _Log(), _Log()
    for log in (first, second):
        agent = ShadowAgent(
            _Engine(), _Engine("shadow"), log, policy=_policy(sample_rate=0.5), clock=lambda: NOW
        )
        await agent.ask(_request())
        await agent.aclose()
    assert len(first.records) == len(second.records), "sampling must not depend on chance"
    assert len(first.records) in {0, 1}


@pytest.mark.anyio
async def test_a_zero_rate_shadows_nothing() -> None:
    shadow = _Engine("shadow")
    agent = ShadowAgent(
        _Engine(), shadow, _Log(), policy=_policy(sample_rate=0.0), clock=lambda: NOW
    )
    await agent.ask(_request())
    await agent.aclose()
    assert shadow.requests == []


@pytest.mark.anyio
async def test_the_daily_cap_stops_shadowing_once_it_is_spent() -> None:
    shadow = _Engine("shadow", cost=0.05)
    agent = ShadowAgent(
        _Engine(), shadow, _Log(), policy=_policy(daily_cap_usd=0.05), clock=lambda: NOW
    )
    for _ in range(3):
        await agent.ask(_request())
    await agent.aclose()
    assert len(shadow.requests) == 1, "the cap buys one shadow, not three"


@pytest.mark.anyio
async def test_an_unreported_cost_is_charged_its_ceiling() -> None:
    shadow = _Engine("shadow", known=False)
    agent = ShadowAgent(
        _Engine(), shadow, _Log(), policy=_policy(daily_cap_usd=0.1), clock=lambda: NOW
    )
    for _ in range(3):
        await agent.ask(_request())
    await agent.aclose()
    assert len(shadow.requests) == 2, "an unmeasured shadow is never cheaper than its ceiling"


@pytest.mark.anyio
async def test_the_concurrency_bound_skips_rather_than_queues() -> None:
    blocked = _Blocked()
    agent = ShadowAgent(
        _Engine(), blocked, _Log(), policy=_policy(concurrency=1), clock=lambda: NOW
    )
    await agent.ask(_request(question="one"))
    await asyncio.wait_for(blocked.started.wait(), 1)
    await agent.ask(_request(question="two"))
    blocked.release.set()
    await agent.aclose()
    assert len(blocked.requests) == 1, "a shadow is skipped while one is in flight"


@pytest.mark.anyio
async def test_a_record_store_failure_does_not_reach_the_asker() -> None:
    log = _Log()
    log.fail = True
    agent = ShadowAgent(_Engine(), _Engine("shadow"), log, policy=_policy(), clock=lambda: NOW)
    answer = await agent.ask(_request())
    await agent.aclose()
    assert answer.text == "live"


def test_the_same_content_is_the_same_question() -> None:
    assert question_id(_request()) == question_id(_request())
    assert question_id(_request()) != question_id(_request(question="another"))
    assert question_id(_request()) == question_id(
        replace(_request(), sensitivity=frozenset({"private"}))
    ), "the labels a question carries do not change the question"


def test_the_policy_refuses_a_value_it_cannot_mean() -> None:
    with pytest.raises(ValueError, match="sample_rate"):
        _policy(sample_rate=1.5)
    with pytest.raises(ValueError, match="daily_cap_usd"):
        _policy(daily_cap_usd=0)
    with pytest.raises(ValueError, match="at least one task"):
        _policy(tasks=frozenset())


@pytest.mark.anyio
async def test_the_record_carries_the_decision_the_core_named() -> None:
    log = _Log()
    agent = ShadowAgent(_Engine(), _Engine("shadow"), log, policy=_policy(), clock=lambda: NOW)
    await agent.ask(_request(correlation="decision-1"))
    await agent.ask(_request(question="another", correlation="decision-1"))
    await agent.aclose()
    assert [record.correlation for record in log.records] == ["decision-1", "decision-1"], (
        "two questions of one decision stay joinable by it"
    )


def test_a_decision_name_does_not_change_the_question() -> None:
    assert question_id(_request(correlation="decision-1")) == question_id(_request())


def test_the_clock_a_question_is_asked_at_does_not_change_it() -> None:
    """#1770 F12: NOW is the deployment's clock, so a re-run of one event is one question."""

    def _asked_at(time: str, weekday: str) -> AskRequest:
        return replace(
            _request(),
            context=(
                ContextBlock("EVENT", '{"id": "ev-1"}'),
                ContextBlock("NOW", json.dumps({"time": time, "weekday": weekday})),
            ),
        )

    early = _asked_at("2026-10-28T12:00:00+00:00", "Wednesday")
    late = _asked_at("2026-10-30T09:30:00+00:00", "Friday")
    assert question_id(early) == question_id(late), "the same event is the same question"


def test_the_zone_note_in_the_framing_does_not_change_it() -> None:
    """#1770 F12: ``asking.in_user_zone`` appends the current time to the instructions."""
    zone_note = "\n\nThe user is in Asia/Shanghai; it is 20:00 on Wednesday."
    assert question_id(_request()) == question_id(
        replace(_request(), instructions=_request().instructions + zone_note)
    )
