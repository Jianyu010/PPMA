"""Tests for ``CallPolicyAgent``: the one retry level for an engine call (ADR-0028 §6, #157)."""

import asyncio
import selectors
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskAnswer,
    AskBudget,
    AskRequest,
    BudgetExhaustedError,
    ContextBlock,
    JsonShape,
    PermanentInferenceError,
    TransientInferenceError,
    Usage,
    is_transient,
)

NOW = datetime(2026, 10, 17, 8, 0, 0, tzinfo=UTC)


def _request(deadline: datetime | None = None) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="SECRET-PREAMBLE",
        question="q",
        shape=JsonShape({"type": "object"}),
        context=(ContextBlock("NOW", '"t"'),),
        deadline=deadline,
    )


class _Flaky:
    """Fails with each scripted error in turn, then answers like a fake agent."""

    def __init__(self, *errors: Exception) -> None:
        self._errors = list(errors)
        self._inner = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: NOW)
        self.calls = 0

    @property
    def name(self) -> str:
        return "flaky"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        if self._errors:
            raise self._errors.pop(0)
        return await self._inner.ask(request)


class _Measured:
    """Wraps an agent so its answer reports a usage a test chose (#2021)."""

    def __init__(self, usage: Usage, inner: _Flaky) -> None:
        self._usage = usage
        self._inner = inner

    @property
    def name(self) -> str:
        return "measured"

    async def ask(self, request: AskRequest) -> AskAnswer:
        return replace(await self._inner.ask(request), usage=self._usage)


class _Clock:
    """A clock the recorded sleeps move forward."""

    def __init__(self) -> None:
        self.now = NOW
        self.slept: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


def _policy_agent(inner: _Flaky, clock: _Clock) -> CallPolicyAgent:
    return CallPolicyAgent(inner, clock=clock, policy=CallPolicy(), sleep=clock.sleep)


def test_a_transient_failure_is_retried_with_backoff_and_counted() -> None:
    clock = _Clock()
    inner = _Flaky(TransientInferenceError("503"), TransientInferenceError("timeout"))
    answer = asyncio.run(_policy_agent(inner, clock).ask(_request()))
    assert answer.json == {"verdict": "noise"}
    assert inner.calls == 3
    assert clock.slept == [2.0, 4.0]
    # The two failed calls count toward the answer's calls (the cost basis).
    assert answer.calls == 3
    assert answer.provenance.adapter == "fake"


def test_an_answer_on_the_first_try_is_returned_unchanged() -> None:
    clock = _Clock()
    inner = _Flaky()
    agent = _policy_agent(inner, clock)
    answer = asyncio.run(agent.ask(_request()))
    assert answer.calls == 1
    assert clock.slept == []
    assert agent.name == "flaky"


@pytest.mark.parametrize(
    "error",
    [
        PermanentInferenceError("HTTP 400"),
        AnswerShapeError("broke its shape twice"),
        BudgetExhaustedError("cap reached"),
        TimeoutError("bare: an adapter forgot to classify it"),
    ],
)
def test_a_permanent_failure_is_raised_at_once(error: Exception) -> None:
    clock = _Clock()
    inner = _Flaky(error)
    with pytest.raises(type(error)):
        asyncio.run(_policy_agent(inner, clock).ask(_request()))
    assert inner.calls == 1
    assert clock.slept == []


def test_the_attempts_are_bounded_and_the_last_error_is_raised() -> None:
    clock = _Clock()
    errors = [TransientInferenceError(f"503 #{n}") for n in range(1, 7)]
    inner = _Flaky(*errors)
    with pytest.raises(TransientInferenceError, match="503 #5") as info:
        asyncio.run(_policy_agent(inner, clock).ask(_request()))
    assert is_transient(info.value)
    assert inner.calls == 5
    assert clock.slept == [2.0, 4.0, 8.0, 16.0]


def test_the_wait_is_capped() -> None:
    policy = CallPolicy(max_attempts=6, base_delay=2.0, max_delay=10.0)
    assert [policy.delay(n) for n in range(1, 6)] == [2.0, 4.0, 8.0, 10.0, 10.0]


def test_no_retry_starts_at_or_past_the_deadline() -> None:
    clock = _Clock()
    inner = _Flaky(*[TransientInferenceError(f"503 #{n}") for n in range(1, 6)])
    # 2 s + 4 s of waits fit before the deadline; the next 8 s wait would end past it.
    deadline = NOW + timedelta(seconds=10)
    with pytest.raises(TransientInferenceError, match="503 #3"):
        asyncio.run(_policy_agent(inner, clock).ask(_request(deadline)))
    assert inner.calls == 3
    assert clock.slept == [2.0, 4.0]


def test_a_policy_needs_at_least_one_attempt_and_no_negative_wait() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        CallPolicy(max_attempts=0)
    with pytest.raises(ValueError, match="must not be negative"):
        CallPolicy(base_delay=-1.0)


def test_the_answer_keeps_the_inner_provenance_and_usage() -> None:
    clock = _Clock()
    inner = _Flaky(TransientInferenceError("503"))
    answer = asyncio.run(_policy_agent(inner, clock).ask(_request()))
    direct = asyncio.run(
        FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: NOW).ask(_request())
    )
    assert answer == replace(direct, calls=2)


def test_a_failed_reask_counts_both_of_its_engine_calls() -> None:
    clock = _Clock()
    failed = TransientInferenceError("the re-ask timed out")
    failed.calls = 2  # what answer_with_reask sets when the re-ask is the call that failed
    inner = _Flaky(failed)
    answer = asyncio.run(_policy_agent(inner, clock).ask(_request()))
    assert answer.calls == 3


def test_answer_with_reask_marks_a_failed_reask_with_two_calls() -> None:
    from ppma.hyper_agent.adapters.agents._render import RawAnswer, ReAsk, answer_with_reask
    from ppma.hyper_agent.ports import ModelProvenance, Usage

    async def call(reask: ReAsk | None) -> RawAnswer:
        if reask is not None:
            raise TransientInferenceError("503 on the re-ask")
        provenance = ModelProvenance(adapter="t", model=None, at=NOW)
        return RawAnswer(text="not json", usage=Usage(), provenance=provenance)

    with pytest.raises(TransientInferenceError) as info:
        asyncio.run(answer_with_reask(_request(), call))
    assert info.value.calls == 2


def test_preflight_refused_reask_does_not_spend_an_extra_engine_call() -> None:
    """#157: one malformed reply + unsent re-ask costs one call, not two."""
    from ppma.hyper_agent.adapters.agents._render import RawAnswer, ReAsk, answer_with_reask
    from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent
    from ppma.hyper_agent.ports import ModelProvenance, Usage

    class ReaskPreflight:
        name = "reask-preflight"

        def __init__(self) -> None:
            self.sent = 0
            self.refused = 0

        async def ask(self, request: AskRequest) -> AskAnswer:
            async def call(reask: ReAsk | None) -> RawAnswer:
                if reask is not None:
                    self.refused += 1
                    error = BudgetExhaustedError("the repair request was rejected before egress")
                    error.calls = 0
                    raise error
                self.sent += 1
                return RawAnswer(
                    text="not json",
                    usage=Usage(),
                    provenance=ModelProvenance(adapter=self.name, model=None, at=NOW),
                )

            return await answer_with_reask(request, call)

    inner = ReaskPreflight()
    cap = CallCap(2)
    agent = CappedAgent(inner, cap)
    with pytest.raises(BudgetExhaustedError, match="repair request") as raised:
        asyncio.run(agent.ask(_request()))
    assert raised.value.calls == 1, "the first request reached the engine; the repair did not"
    assert inner.sent == 1
    assert inner.refused == 1
    assert cap.render() == {"max_calls": 2, "sent": 1, "refused": 0}


@pytest.mark.parametrize("reask_calls", [0, 1, 2])
def test_reask_error_preserves_reported_egress(reask_calls: int) -> None:
    """#157: never turn a known-zero refusal into an invented model call."""
    from ppma.hyper_agent.adapters.agents._render import RawAnswer, ReAsk, answer_with_reask
    from ppma.hyper_agent.ports import ModelProvenance, Usage

    async def call(reask: ReAsk | None) -> RawAnswer:
        if reask is not None:
            failed = TransientInferenceError("reask failed")
            failed.calls = reask_calls
            raise failed
        return RawAnswer(
            text="not json",
            usage=Usage(),
            provenance=ModelProvenance(adapter="stub", model=None, at=NOW),
        )

    with pytest.raises(TransientInferenceError, match="reask failed") as raised:
        asyncio.run(answer_with_reask(_request(), call))
    assert raised.value.calls == reask_calls + 1


def test_two_invalid_shape_responses_report_both_engine_calls() -> None:
    """A second malformed answer is permanent, but two model calls were spent (#157)."""
    from ppma.hyper_agent.adapters.agents._render import RawAnswer, ReAsk, answer_with_reask
    from ppma.hyper_agent.ports import ModelProvenance, Usage

    count = 0

    async def call(reask: ReAsk | None) -> RawAnswer:
        nonlocal count
        count += 1
        return RawAnswer(
            text="not json",
            usage=Usage(),
            provenance=ModelProvenance(adapter="stub", model=None, at=NOW),
        )

    with pytest.raises(AnswerShapeError) as raised:
        asyncio.run(answer_with_reask(_request(), call))
    assert count == 2
    assert raised.value.calls == 2


class _VirtualTimeSelector(selectors.DefaultSelector):
    """Polls without blocking; a wait the loop would block for moves virtual time instead."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        events = super().select(0)
        if not events and timeout is not None and timeout > 0:
            self.now += timeout
        elif not events and timeout is None:
            raise RuntimeError("virtual-time loop would block forever")
        return events


class _VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose ``time()`` only moves when every task waits on a timer.

    ``asyncio.sleep`` and ``asyncio.timeout_at`` then follow a test's scripted timeline exactly,
    however busy the machine is, so wall-budget tests assert outcomes instead of margins.
    """

    def __init__(self) -> None:
        self._virtual = _VirtualTimeSelector()
        super().__init__(self._virtual)
        # A jump lands exactly on the next timer, so only that one is due; a platform's real timer
        # resolution (64 Hz on Windows: 15.6 ms) would make a later handle look due in the same
        # step and fire the budget's timeout early.
        self._clock_resolution = 1e-9

    def time(self) -> float:
        return self._virtual.now


def test_retries_share_one_wall_budget_without_absolute_deadline() -> None:
    """A short ask budget must not multiply across transient retries."""

    async def scenario() -> None:
        class SlowTransient:
            name = "slow"

            def __init__(self) -> None:
                self.calls = 0
                self.seen_budgets: list[float | None] = []

            async def ask(self, request: AskRequest) -> AskAnswer:
                self.calls += 1
                self.seen_budgets.append(request.budget.max_seconds)
                await asyncio.sleep(0.025)
                raise TransientInferenceError("503")

        inner = SlowTransient()
        agent = CallPolicyAgent(
            inner,
            clock=lambda: NOW,
            policy=CallPolicy(max_attempts=5, base_delay=0.01, max_delay=0.01),
        )
        request = replace(_request(), budget=AskBudget(max_seconds=0.065))
        start = asyncio.get_running_loop().time()
        # 0-25 ms attempt 1 fails, 10 ms backoff, 35-60 ms attempt 2 gets the 30 ms left and
        # fails; a 10 ms backoff no longer fits the 5 ms left, so the 503 is raised.
        with pytest.raises(TransientInferenceError):
            await agent.ask(request)
        elapsed = asyncio.get_running_loop().time() - start
        assert elapsed == pytest.approx(0.06)
        assert inner.calls == 2
        assert inner.seen_budgets == pytest.approx([0.065, 0.03])

    asyncio.run(scenario(), loop_factory=_VirtualTimeLoop)


def test_inflight_attempt_is_cancelled_at_global_budget() -> None:
    async def scenario() -> None:
        class Hanging:
            name = "hanging"

            async def ask(self, request: AskRequest) -> AskAnswer:
                await asyncio.sleep(1)
                raise AssertionError("unreachable")

        agent = CallPolicyAgent(Hanging(), clock=lambda: NOW)
        with pytest.raises(BudgetExhaustedError, match="budget exhausted"):
            await agent.ask(replace(_request(), budget=AskBudget(max_seconds=0.02)))

    asyncio.run(scenario())


def test_absolute_deadline_keeps_per_attempt_budget_semantics() -> None:
    async def scenario() -> None:
        clock = _Clock()
        inner = _Flaky(TransientInferenceError("503"))
        agent = _policy_agent(inner, clock)
        request = replace(
            _request(NOW + timedelta(seconds=30)),
            budget=AskBudget(max_seconds=1.0),
        )
        answer = await agent.ask(request)
        assert answer.calls == 2
        assert inner.calls == 2
        assert clock.slept == [2.0]

    asyncio.run(scenario())


class _Recording:
    """Records the wall bound each attempt was given, then answers like a fake agent."""

    name = "recording"

    def __init__(self) -> None:
        self.budgets: list[float | None] = []
        self._inner = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: NOW)

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.budgets.append(request.budget.max_seconds)
        return await self._inner.ask(request)


def test_an_ask_that_sets_no_wall_bound_takes_the_configured_limit() -> None:
    """#564: a slow model gets a longer per-ask limit by configuration, and the ask uses it."""
    inner = _Recording()
    agent = CallPolicyAgent(inner, clock=lambda: NOW, ask_seconds=600.0)
    asyncio.run(agent.ask(_request()))
    # The attempt gets the remaining wall time, a hair under the limit the policy set; the coarse
    # tolerance allows the real clock to advance between arming the timeout and the attempt.
    assert inner.budgets == pytest.approx([600.0], rel=1e-3)


def test_an_ask_that_sets_its_own_wall_bound_keeps_it() -> None:
    """A dispatch's envelope or the connection test names its own bound; configuration keeps it."""
    inner = _Recording()
    agent = CallPolicyAgent(inner, clock=lambda: NOW, ask_seconds=600.0)
    asyncio.run(agent.ask(replace(_request(), budget=AskBudget(max_seconds=30.0))))
    assert inner.budgets == pytest.approx([30.0], rel=1e-3)


def test_a_deadline_bounds_an_ask_within_the_configured_limit() -> None:
    """The deadline still wins over a configured limit longer than the time it leaves."""
    inner = _Recording()
    agent = CallPolicyAgent(inner, clock=lambda: NOW, ask_seconds=600.0)
    asyncio.run(agent.ask(_request(NOW + timedelta(seconds=30))))
    assert inner.budgets == pytest.approx([30.0], rel=1e-3)


@pytest.mark.parametrize("limit", [0.0, -1.0, float("inf"), float("nan")])
def test_an_unbounded_or_non_positive_configured_limit_is_refused(limit: float) -> None:
    with pytest.raises(ValueError, match="ask_seconds"):
        CallPolicyAgent(FakeAgent(clock=lambda: NOW), clock=lambda: NOW, ask_seconds=limit)


def test_timeout_after_retry_accounts_for_inflight_call() -> None:
    async def scenario() -> None:
        class RetryThenHang:
            name = "retry-then-hang"
            calls = 0

            async def ask(self, request: AskRequest) -> AskAnswer:
                self.calls += 1
                if self.calls == 1:
                    raise TransientInferenceError("503")
                await asyncio.sleep(1)
                raise AssertionError("unreachable")

        inner = RetryThenHang()
        agent = CallPolicyAgent(
            inner,
            clock=lambda: NOW,
            policy=CallPolicy(base_delay=0.0),
        )
        with pytest.raises(BudgetExhaustedError) as info:
            await agent.ask(replace(_request(), budget=AskBudget(max_seconds=0.025)))
        assert inner.calls == 2
        assert info.value.calls == 2

    asyncio.run(scenario())


def test_expired_deadline_is_permanent_without_engine_call() -> None:
    clock = _Clock()
    inner = _Flaky()
    request = _request(NOW - timedelta(seconds=1))
    with pytest.raises(BudgetExhaustedError) as info:
        asyncio.run(_policy_agent(inner, clock).ask(request))
    assert inner.calls == 0
    assert info.value.calls == 0


def test_zero_seconds_budget_is_permanent_and_does_not_bill_a_call() -> None:
    clock = _Clock()
    inner = _Flaky()
    request = replace(_request(), budget=AskBudget(max_seconds=0.0))
    with pytest.raises(BudgetExhaustedError) as info:
        asyncio.run(_policy_agent(inner, clock).ask(request))
    assert inner.calls == 0
    assert info.value.calls == 0


def test_reported_usage_survives_a_transport_retry() -> None:
    failed = TransientInferenceError("repair connection closed")
    failed.calls = 2
    failed.usage = Usage(input_tokens=23, output_tokens=7)
    engine = _Flaky(failed)
    baseline = asyncio.run(_Flaky().ask(_request()))
    answer = asyncio.run(
        CallPolicyAgent(
            engine,
            clock=lambda: NOW,
            policy=CallPolicy(max_attempts=2, base_delay=0),
        ).ask(_request())
    )
    assert answer.calls == baseline.calls + 2
    assert answer.usage.input_tokens == baseline.usage.input_tokens + 23
    assert answer.usage.output_tokens == baseline.usage.output_tokens + 7


def test_reported_usage_survives_a_terminal_failure_after_retry() -> None:
    first = TransientInferenceError("lost after response")
    first.usage = Usage(input_tokens=23, output_tokens=7)
    last = AnswerShapeError("bad shape")
    last.usage = Usage(input_tokens=11, output_tokens=3)
    with pytest.raises(AnswerShapeError) as caught:
        asyncio.run(
            CallPolicyAgent(
                _Flaky(first, last),
                clock=lambda: NOW,
                policy=CallPolicy(max_attempts=2, base_delay=0),
            ).ask(_request())
        )
    assert caught.value.calls == 2
    assert caught.value.usage == Usage(input_tokens=34, output_tokens=10)


def test_an_unmeasured_leg_is_left_out_rather_than_counted_as_zero() -> None:
    """#2021: ``Usage()`` for a leg that reported nothing erased what the other leg measured."""
    measured = TransientInferenceError("connection closed after the response")
    measured.calls = 1
    measured.usage = Usage(input_tokens=23, output_tokens=7, cache_read_tokens=100)
    unmeasured = AnswerShapeError("bad shape")  # its usage stays None: unknown, not zero
    with pytest.raises(AnswerShapeError) as caught:
        asyncio.run(
            CallPolicyAgent(
                _Flaky(measured, unmeasured),
                clock=lambda: NOW,
                policy=CallPolicy(max_attempts=2, base_delay=0),
            ).ask(_request())
        )
    assert caught.value.usage == Usage(input_tokens=23, output_tokens=7, cache_read_tokens=100)


def test_a_retry_that_reported_nothing_does_not_claim_a_complete_measurement() -> None:
    """#2021: the summed total keeps what the answer measured and states it is a lower bound."""
    inner = _Flaky(TransientInferenceError("connection closed before a response"))
    answer = asyncio.run(
        CallPolicyAgent(
            _Measured(Usage(input_tokens=11, output_tokens=3, cost_known=True), inner),
            clock=lambda: NOW,
            policy=CallPolicy(max_attempts=2, base_delay=0),
        ).ask(_request())
    )
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (11, 3)
    assert answer.usage.cost_known is False, "a leg went unmeasured, so this is not the whole cost"


def test_the_reask_path_keeps_the_first_calls_cache_counts_when_the_reask_reports_nothing() -> None:
    """#2021: the fabricated zero on the failed re-ask wiped the first call's cache counts."""
    from ppma.hyper_agent.adapters.agents._render import RawAnswer, ReAsk, answer_with_reask
    from ppma.hyper_agent.ports import ModelProvenance

    async def call(reask: ReAsk | None) -> RawAnswer:
        if reask is not None:
            raise TransientInferenceError("503 on the re-ask")
        return RawAnswer(
            text="not json",
            usage=Usage(input_tokens=5, output_tokens=2, cache_read_tokens=100),
            provenance=ModelProvenance(adapter="t", model=None, at=NOW),
        )

    with pytest.raises(TransientInferenceError) as info:
        asyncio.run(answer_with_reask(_request(), call))
    assert info.value.usage == Usage(input_tokens=5, output_tokens=2, cache_read_tokens=100)


def _rate_limited(retry_after: float | None = None) -> TransientInferenceError:
    error = TransientInferenceError("HTTP 429")
    error.retry_after = retry_after
    return error


def test_a_rate_limit_then_an_answer_is_retried_within_the_cap() -> None:
    clock = _Clock()
    inner = _Flaky(_rate_limited(), _rate_limited())
    policy = CallPolicy(max_attempts=5, base_delay=5.0, max_delay=30.0)
    agent = CallPolicyAgent(inner, clock=clock, policy=policy, sleep=clock.sleep)
    answer = asyncio.run(agent.ask(_request()))
    assert answer.json == {"verdict": "noise"}
    assert clock.slept == [5.0, 10.0]


def test_a_rate_limit_that_never_clears_stops_at_the_attempt_cap() -> None:
    clock = _Clock()
    inner = _Flaky(*[_rate_limited() for _ in range(20)])
    policy = CallPolicy(max_attempts=5, base_delay=5.0, max_delay=30.0)
    agent = CallPolicyAgent(inner, clock=clock, policy=policy, sleep=clock.sleep)
    with pytest.raises(TransientInferenceError):
        asyncio.run(agent.ask(_request(deadline=NOW + timedelta(seconds=600))))
    assert inner.calls == 5
    assert sum(clock.slept) == 5.0 + 10.0 + 20.0 + 30.0


def test_retry_after_raises_the_wait_but_never_above_its_cap() -> None:
    clock = _Clock()
    inner = _Flaky(_rate_limited(7.0), _rate_limited(500.0))
    policy = CallPolicy(base_delay=2.0, max_delay=16.0, max_retry_after=30.0)
    agent = CallPolicyAgent(inner, clock=clock, policy=policy, sleep=clock.sleep)
    asyncio.run(agent.ask(_request(deadline=NOW + timedelta(seconds=600))))
    assert clock.slept == [7.0, 30.0]


def test_jitter_stretches_the_wait_by_at_most_its_fraction() -> None:
    clock = _Clock()
    inner = _Flaky(_rate_limited())
    policy = CallPolicy(base_delay=4.0, jitter=0.25)
    agent = CallPolicyAgent(inner, clock=clock, policy=policy, sleep=clock.sleep, roll=lambda: 0.5)
    asyncio.run(agent.ask(_request()))
    assert clock.slept == [4.5]


def test_a_non_transient_error_is_not_retried_with_the_rate_limit_policy() -> None:
    clock = _Clock()
    inner = _Flaky(PermanentInferenceError("HTTP 401"))
    policy = CallPolicy(max_attempts=5, base_delay=5.0, max_delay=30.0)
    agent = CallPolicyAgent(inner, clock=clock, policy=policy, sleep=clock.sleep)
    with pytest.raises(PermanentInferenceError):
        asyncio.run(agent.ask(_request()))
    assert inner.calls == 1
    assert clock.slept == []


def test_jitter_never_pushes_a_wait_past_its_cap() -> None:
    policy = CallPolicy(base_delay=5.0, max_delay=30.0, jitter=0.25, max_retry_after=30.0)
    assert policy.delay(5, roll=0.99) == 30.0
    assert policy.delay(1, retry_after=30.0, roll=0.99) == 30.0


def test_retry_after_is_ignored_by_default() -> None:
    assert CallPolicy().delay(1, retry_after=30.0) == 2.0


@pytest.mark.parametrize("retry_after", [0.0, 1.0])
def test_a_small_retry_after_does_not_lift_the_backoff_ceiling(retry_after: float) -> None:
    policy = CallPolicy(base_delay=2.0, max_delay=16.0, max_retry_after=30.0)
    assert policy.delay(5, retry_after=retry_after) == 16.0
