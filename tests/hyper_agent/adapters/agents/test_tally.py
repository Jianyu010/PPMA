"""Tests for ``TallyAgent``: live calls against cassette hits and misses (PPMA#324)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.tally import (
    RECENT_REFUSALS,
    CallCap,
    CappedAgent,
    TallyAgent,
)
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    ContextBlock,
    EngineTrust,
    JsonShape,
    NotClearedError,
    OptionsShape,
    ServiceClass,
    Task,
    TextShape,
    TransientInferenceError,
    TrustLevel,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


def _request(question: str = "q") -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="i",
        question=question,
        shape=JsonShape({"type": "object"}),
        context=(ContextBlock("NOW", '"t"'),),
    )


class _Costly:
    """A live agent whose every answer costs one call, 10 tokens in and 2 out."""

    def __init__(self, usage: Usage | None = None) -> None:
        self._inner = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)
        self._usage = usage or Usage(input_tokens=10, output_tokens=2, cost_usd=0.01)

    @property
    def name(self) -> str:
        return "costly"

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self._inner.ask(request)
        return AskAnswer(
            text=answer.text,
            json=answer.json,
            options=answer.options,
            calibrated=answer.calibrated,
            provenance=answer.provenance,
            usage=self._usage,
        )


def test_live_mode_counts_every_answer_as_live() -> None:
    tally = TallyAgent(_Costly())
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request()))
    snapshot = tally.snapshot()
    assert snapshot["mode"] == "live"
    assert snapshot["cassette"] is None
    assert snapshot["live"] == {
        "asks": 2,
        "calls": 2,
        "input_tokens": 20,
        "output_tokens": 4,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_unreported": {"read": 2, "write": 2},
    }
    assert snapshot["hits"]["asks"] == 0
    assert snapshot["misses"] == 0
    assert snapshot["failures"] == {"transient": 0, "permanent": 0, "not_cleared": 0}
    assert snapshot["tasks"] == {
        "ingest.gate": {
            "live": 2,
            "hits": 0,
            "calls": 2,
            "live_input_tokens": 20,
            "live_output_tokens": 4,
            "replay_input_tokens": 0,
            "replay_output_tokens": 0,
            "transient": 0,
            "permanent": 0,
            "not_cleared": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_read_unreported": 2,
            "cache_write_unreported": 2,
        }
    }
    assert tally.name == "costly"


def test_cache_tokens_sum_the_reported_asks_and_count_the_rest() -> None:
    # #776: a reported zero is a zero; an unreported count is unknown and only counted as such.
    reported = TallyAgent(
        _Costly(Usage(input_tokens=10, cache_read_tokens=8, cache_write_tokens=2))
    )
    asyncio.run(reported.ask(_request()))
    asyncio.run(reported.ask(_request()))
    live = reported.snapshot()["live"]
    assert (live["cache_read_tokens"], live["cache_write_tokens"]) == (16, 4)
    assert live["cache_unreported"] == {"read": 0, "write": 0}
    reads_only = TallyAgent(_Costly(Usage(input_tokens=10, cache_read_tokens=0)))
    asyncio.run(reads_only.ask(_request()))
    live = reads_only.snapshot()["live"]
    assert (live["cache_read_tokens"], live["cache_write_tokens"]) == (0, 0)
    assert live["cache_unreported"] == {"read": 0, "write": 1}


def test_record_mode_counts_live_calls_and_hits_apart(tmp_path: Path) -> None:
    store = CassetteStore.open(tmp_path / "take.json", mode="record")
    tally = TallyAgent(ReplayAgent(store, _Costly()), mode="record", cassette=store)
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request("other")))
    snapshot = tally.snapshot()
    assert snapshot["cassette"] == {"path": str(tmp_path / "take.json"), "records": 2}
    assert snapshot["live"]["asks"] == 2
    assert snapshot["hits"] == {
        "asks": 1,
        "calls": 1,
        "input_tokens": 10,
        "output_tokens": 2,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_unreported": {"read": 1, "write": 1},
    }
    assert snapshot["tasks"]["ingest.gate"]["live"] == 2
    assert snapshot["tasks"]["ingest.gate"]["hits"] == 1
    per_task = snapshot["tasks"]["ingest.gate"]
    assert per_task["live_input_tokens"] == snapshot["live"]["input_tokens"]
    assert per_task["live_output_tokens"] == snapshot["live"]["output_tokens"]
    assert per_task["replay_input_tokens"] == snapshot["hits"]["input_tokens"]
    assert per_task["replay_output_tokens"] == snapshot["hits"]["output_tokens"]


def test_replay_mode_counts_hits_and_misses(tmp_path: Path) -> None:
    path = tmp_path / "take.json"
    asyncio.run(ReplayAgent(CassetteStore.open(path, mode="record"), _Costly()).ask(_request()))
    store = CassetteStore.open(path, mode="replay")
    tally = TallyAgent(ReplayAgent(store), mode="replay", cassette=store)
    asyncio.run(tally.ask(_request()))
    with pytest.raises(ReplayMiss):
        asyncio.run(tally.ask(_request("unrecorded")))
    snapshot = tally.snapshot()
    assert snapshot["live"]["asks"] == 0
    assert snapshot["hits"]["asks"] == 1
    assert snapshot["misses"] == 1


def test_failed_asks_are_counted_by_kind_and_re_raised() -> None:
    agent = FakeAgent(
        {"ingest.gate": [TransientInferenceError("timeout"), AnswerShapeError("bad"), {"x": 1}]},
        clock=lambda: FIXED_TIME,
    )
    tally = TallyAgent(agent)
    with pytest.raises(TransientInferenceError):
        asyncio.run(tally.ask(_request()))
    with pytest.raises(AnswerShapeError):
        asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request()))
    snapshot = tally.snapshot()
    assert snapshot["failures"] == {"transient": 1, "permanent": 1, "not_cleared": 0}
    assert snapshot["live"]["asks"] == 1
    assert snapshot["tasks"]["ingest.gate"] == {
        "live": 1,
        "hits": 0,
        "calls": 1,
        "live_input_tokens": 0,
        "live_output_tokens": 0,
        "replay_input_tokens": 0,
        "replay_output_tokens": 0,
        "transient": 1,
        "permanent": 1,
        "not_cleared": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_read_unreported": 1,
        "cache_write_unreported": 1,
    }


def test_an_engine_refusal_counts_as_permanent_and_not_cleared() -> None:
    """Over-blocking is measurable (ADR-0033, #437): a ``NotClearedError`` is counted apart."""
    engine = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)
    tally = TallyAgent(ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)))
    with pytest.raises(NotClearedError):
        asyncio.run(tally.ask(_request()))
    snapshot = tally.snapshot()
    assert snapshot["failures"] == {"transient": 0, "permanent": 1, "not_cleared": 1}
    assert snapshot["tasks"]["ingest.gate"]["not_cleared"] == 1
    assert engine.requests == []


def test_the_tally_keeps_the_latest_refusals_with_their_missing_labels() -> None:
    """#530: the home screen shows a refusal while its engine is still not cleared for it."""
    engine = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)
    tally = TallyAgent(
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)), clock=lambda: FIXED_TIME
    )
    for _ in range(RECENT_REFUSALS + 3):
        with pytest.raises(NotClearedError):
            asyncio.run(tally.ask(_request()))
    refused = tally.snapshot()["refused"]
    assert len(refused) == RECENT_REFUSALS
    assert refused[-1] == {
        "at": FIXED_TIME.isoformat(),
        "task": "ingest.gate",
        "engine": "fake",
        "level": "cloud",
        "missing": ["financial", "health", "personal"],  # unstamped: every sensitive label
    }


def test_an_agent_counted_over_the_tally_adds_to_it() -> None:
    """A mission's own agent (#164) reports into the shared tally, like every other ask."""
    tally = TallyAgent(FakeAgent())
    mission = tally.over(FakeAgent())
    asyncio.run(mission.ask(_request()))
    asyncio.run(tally.ask(_request()))
    assert tally.snapshot()["live"]["asks"] == 2
    assert mission.name == "fake"


class _Down:
    """A live agent that fails every attempt transiently."""

    name = "down"

    def __init__(self) -> None:
        self.attempts = 0

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.attempts += 1
        raise TransientInferenceError("engine down")


def test_the_cap_refuses_attempts_past_max_calls() -> None:
    cap = CallCap(2)
    tally = TallyAgent(CappedAgent(_Costly(), cap), cap=cap)
    asyncio.run(tally.ask(_request("a")))
    asyncio.run(tally.ask(_request("b")))
    with pytest.raises(BudgetExhaustedError, match="cap of 2 model calls"):
        asyncio.run(tally.ask(_request("c")))
    snapshot = tally.snapshot()
    assert snapshot["cap"] == {"max_calls": 2, "sent": 2, "refused": 1}
    assert snapshot["live"]["calls"] == 2


def test_trust_refusal_does_not_spend_call_cap() -> None:
    """#157: an unsent trust refusal must not consume the take's engine-call budget."""
    cap = CallCap(1)
    engine = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)
    refused = CappedAgent(ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)), cap)
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(refused.ask(_request()))
    assert raised.value.calls == 0
    assert engine.requests == []
    assert cap.render() == {"max_calls": 1, "sent": 0, "refused": 0}

    # A genuinely sent request still uses the original allowance.
    answer = asyncio.run(CappedAgent(engine, cap).ask(_request()))
    assert answer.calls == 1
    assert len(engine.requests) == 1
    assert cap.render() == {"max_calls": 1, "sent": 1, "refused": 0}


def test_concurrent_trust_refund_does_not_allow_two_shape_reasks_over_cap() -> None:
    """#157/#579: a refunded preflight slot cannot overlap pending re-ask charges."""

    async def scenario() -> None:
        cap = CallCap(2)
        engine = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)

        class DoubleCall:
            name = "double"
            started = 0
            active = 0
            peak = 0

            async def ask(self, request: AskRequest) -> AskAnswer:
                self.started += 1
                self.active += 1
                self.peak = max(self.peak, self.active)
                await asyncio.sleep(0)  # Let another ask try to reserve the same cap.
                self.active -= 1
                return replace(await engine.ask(request), calls=2)

        double = DoubleCall()
        refused = CappedAgent(ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)), cap)
        admitted = CappedAgent(double, cap)
        outcomes = await asyncio.gather(
            refused.ask(_request("not cleared")),
            admitted.ask(_request("first")),
            admitted.ask(_request("second")),
            return_exceptions=True,
        )
        assert isinstance(outcomes[0], NotClearedError)
        assert outcomes[0].calls == 0
        assert isinstance(outcomes[1], AskAnswer)
        assert outcomes[1].calls == 2
        assert isinstance(outcomes[2], BudgetExhaustedError)
        assert outcomes[2].calls == 0
        assert double.started == 1
        assert double.peak == 1
        assert cap.render() == {"max_calls": 2, "sent": 2, "refused": 1}

    asyncio.run(scenario())


def test_cancelled_capped_call_keeps_conservative_reask_reservation() -> None:
    """Unknown transport egress after cancellation must not reopen spent allowance."""

    async def scenario() -> None:
        cap = CallCap(1)
        started = asyncio.Event()

        class Hanging:
            name = "hanging"

            async def ask(self, request: AskRequest) -> AskAnswer:
                started.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        agent = CappedAgent(Hanging(), cap)
        first = asyncio.create_task(agent.ask(_request("first")))
        await started.wait()
        # No lock holds back the preflight check: the extra-call liability is
        # reserved up front, so this second invocation is refused promptly.
        with pytest.raises(BudgetExhaustedError) as raised:
            await asyncio.wait_for(agent.ask(_request("second")), timeout=2)
        assert raised.value.calls == 0
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(BudgetExhaustedError, match="retained unknown-egress attempts"):
            await agent.ask(_request("after cancel"))
        assert cap.render() == {"max_calls": 1, "sent": 1, "refused": 2}

    asyncio.run(scenario())


def test_capped_requests_can_overlap_without_serializing_engine_io() -> None:
    """#157: spare conservative reservations still admit multiple concurrent calls."""

    async def batch(cap: CallCap) -> None:
        started = 0
        both_started = asyncio.Event()
        release = asyncio.Event()
        engine = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)

        class Parallel:
            name = "parallel"

            async def ask(self, request: AskRequest) -> AskAnswer:
                nonlocal started
                started += 1
                if started == 2:
                    both_started.set()
                await release.wait()
                return await engine.ask(request)

        agent = CappedAgent(Parallel(), cap)
        first = asyncio.create_task(agent.ask(_request("a")))
        second = asyncio.create_task(agent.ask(_request("b")))
        await asyncio.wait_for(both_started.wait(), timeout=2)
        release.set()
        answers = await asyncio.gather(first, second)
        assert len(answers) == 2
        assert all(answer.calls == 1 for answer in answers)
        assert started == 2

    cap = CallCap(8)
    asyncio.run(batch(cap))
    # A shared cap may be used in a second event loop; no asyncio.Lock loop binding.
    asyncio.run(batch(cap))
    assert cap.render() == {"max_calls": 8, "sent": 4, "refused": 0}


def test_double_wrapped_cap_does_not_double_charge_or_deadlock() -> None:
    """#157: two direct wrappers for one cap account for one physical invocation."""
    cap = CallCap(2)
    agent = CappedAgent(CappedAgent(_Costly(), cap), cap)
    answer = asyncio.run(asyncio.wait_for(agent.ask(_request()), timeout=2))
    assert answer.calls == 1
    assert cap.sent == 1

    tally = TallyAgent(_Costly(), cap=cap)
    wrapped_mission = tally.over(CappedAgent(_Costly(), cap))
    answer = asyncio.run(asyncio.wait_for(wrapped_mission.ask(_request()), timeout=2))
    assert answer.calls == 1
    assert cap.sent == 2


def test_same_cap_is_charged_once_through_intermediate_trust_wrapper() -> None:
    """#157: nested cap through another adapter is one logical ask in this task."""
    cap = CallCap(2)
    inner = CappedAgent(_Costly(), cap)
    wrapped = ClearedAgent(inner, EngineTrust.of(TrustLevel.LOCAL))
    outer = CappedAgent(wrapped, cap)
    answer = asyncio.run(asyncio.wait_for(outer.ask(_request()), timeout=2))
    assert answer.calls == 1
    assert cap.render() == {"max_calls": 2, "sent": 1, "refused": 0}


def test_nested_custom_retry_cannot_reuse_one_cap_exemption() -> None:
    """#681 F6: a composite reusing the *same* request must fail closed."""

    class SameRequestRetries:
        name = "repeat"

        def __init__(self, inner: CappedAgent) -> None:
            self._inner = inner

        async def ask(self, request: AskRequest) -> AskAnswer:
            for _ in range(6):
                result = await self._inner.ask(request)
            return result

    cap = CallCap(3)
    engine = _Costly()
    inner = CappedAgent(engine, cap)
    outer = CappedAgent(SameRequestRetries(inner), cap)
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(outer.ask(_request()))
    # Unknown composites are not assumed to forward only once; they may be
    # conservatively double charged but never get unlimited free retries.
    assert len(engine._inner.requests) == 1
    assert cap.sent <= cap.max_calls
    assert cap.refused == 1


def test_same_cap_nested_through_retry_policy_counts_each_engine_attempt() -> None:
    """#681 F6: each policy retry pays, even though outer cap is shared."""
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent

    async def no_sleep(_: float) -> None:
        return None

    cap = CallCap(3)
    engine = _Down()
    policy = CallPolicyAgent(
        CappedAgent(engine, cap),
        clock=lambda: FIXED_TIME,
        policy=CallPolicy(max_attempts=5, base_delay=0, max_delay=0),
        sleep=no_sleep,
    )
    agent = CappedAgent(policy, cap)
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(agent.ask(_request()))
    assert engine.attempts == 3, "every retry must meet the same engine-side cap"
    assert cap.render() == {"max_calls": 3, "sent": 3, "refused": 1}


def test_unknown_failure_retains_cap_but_does_not_claim_in_flight() -> None:
    """#681 F7: a failed unknown-egress attempt is no longer running."""

    class UnknownFailure:
        name = "unknown"

        async def ask(self, request: AskRequest) -> AskAnswer:
            raise RuntimeError("unknown transport state")

    cap = CallCap(1)
    agent = CappedAgent(UnknownFailure(), cap)
    with pytest.raises(RuntimeError, match="unknown transport state"):
        asyncio.run(agent.ask(_request()))
    with pytest.raises(BudgetExhaustedError, match="retained unknown-egress attempts"):
        asyncio.run(agent.ask(_request("again")))
    assert cap.render() == {"max_calls": 1, "sent": 1, "refused": 1}


def test_replay_miss_refunds_known_zero_egress(tmp_path: Path) -> None:
    """#157: a known replay miss cannot strand a possible re-ask reservation."""
    store = CassetteStore.open(tmp_path / "empty.json", mode="replay")
    cap = CallCap(1)
    agent = CappedAgent(ReplayAgent(store), cap)
    with pytest.raises(ReplayMiss):
        asyncio.run(agent.ask(_request("missing")))
    assert cap.render() == {"max_calls": 1, "sent": 0, "refused": 0}


def test_reserved_cap_refusal_is_distinct_from_spent_cap() -> None:
    """#157: temporary reservations yield an explicit conservative refusal."""

    async def scenario() -> None:
        cap = CallCap(1)
        started = asyncio.Event()
        release = asyncio.Event()

        class Blocked:
            name = "blocked"

            async def ask(self, request: AskRequest) -> AskAnswer:
                started.set()
                await release.wait()
                return await FakeAgent(clock=lambda: FIXED_TIME).ask(request)

        agent = CappedAgent(Blocked(), cap)
        first = asyncio.create_task(agent.ask(_request("first")))
        await started.wait()
        with pytest.raises(BudgetExhaustedError, match="reserved by in-flight attempts") as raised:
            await agent.ask(_request("second"))
        assert raised.value.calls == 0
        release.set()
        await first
        assert cap.render() == {"max_calls": 1, "sent": 1, "refused": 1}

    asyncio.run(scenario())


def test_call_cap_preflight_exhaustion_reports_zero_calls() -> None:
    """Rejecting a would-be call after the cap is spent must not count as a sent call."""
    cap = CallCap(0)
    agent = CappedAgent(_Costly(), cap)
    with pytest.raises(BudgetExhaustedError) as raised:
        asyncio.run(agent.ask(_request()))
    assert raised.value.calls == 0
    assert cap.render() == {"max_calls": 0, "sent": 0, "refused": 1}


def test_failed_attempts_and_retries_count_against_the_cap() -> None:
    """Under the call policy every retry is an attempt; a night that keeps failing still stops."""
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent

    async def no_sleep(_: float) -> None:
        return None

    down = _Down()
    cap = CallCap(3)
    policy = CallPolicyAgent(
        CappedAgent(down, cap), clock=lambda: FIXED_TIME, policy=CallPolicy(), sleep=no_sleep
    )
    tally = TallyAgent(policy, cap=cap)
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(tally.ask(_request("a")))
    assert down.attempts == 3
    assert cap.render() == {"max_calls": 3, "sent": 3, "refused": 1}
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(tally.ask(_request("b")))
    assert down.attempts == 3, "nothing is sent once the cap is spent"


def test_a_missions_agent_is_under_the_same_cap() -> None:
    cap = CallCap(1)
    tally = TallyAgent(_Costly(), cap=cap)
    mission = tally.over(_Costly())
    asyncio.run(mission.ask(_request("a")))
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(mission.ask(_request("b")))


def test_no_cap_by_default() -> None:
    assert TallyAgent(_Costly()).snapshot()["cap"] is None
    with pytest.raises(ValueError, match="max_calls"):
        CallCap(-1)


class _Reasked:
    """A live agent whose answers broke their shape once: two engine calls per attempt."""

    name = "reasked"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.attempts = 0

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.attempts += 1
        if self.fail:
            error = AnswerShapeError("broke its shape twice")
            error.calls = 2
            raise error
        answer = await _Costly().ask(request)
        return AskAnswer(
            text=answer.text,
            json=answer.json,
            options=answer.options,
            calibrated=answer.calibrated,
            provenance=answer.provenance,
            usage=answer.usage,
            calls=2,
        )


def test_a_reask_counts_against_the_cap() -> None:
    """#529 review: the re-ask is a second engine call inside one admitted attempt."""
    cap = CallCap(3)
    inner = _Reasked()
    agent = CappedAgent(inner, cap)
    asyncio.run(agent.ask(_request("a")))
    asyncio.run(agent.ask(_request("b")))
    assert cap.sent == 4, "one call over the cap at most, counted when the attempt returns"
    with pytest.raises(BudgetExhaustedError):
        asyncio.run(agent.ask(_request("c")))
    assert inner.attempts == 2


def test_a_failed_reask_counts_both_calls() -> None:
    cap = CallCap(5)
    with pytest.raises(AnswerShapeError):
        asyncio.run(CappedAgent(_Reasked(fail=True), cap).ask(_request()))
    assert cap.sent == 2


def test_cache_tokens_are_counted_per_task_too() -> None:
    # #918: the workers block reads mission.run's own cache tokens.
    tally = TallyAgent(_Costly(Usage(input_tokens=10, cache_read_tokens=8, cache_write_tokens=2)))
    asyncio.run(tally.ask(replace(_request(), task="mission.run")))
    asyncio.run(tally.ask(replace(_request(), task="mission.run")))
    unreported = TallyAgent(_Costly(Usage(input_tokens=10)))
    asyncio.run(unreported.ask(replace(_request(), task="mission.run")))
    task = tally.snapshot()["tasks"]["mission.run"]
    assert (task["cache_read_tokens"], task["cache_write_tokens"]) == (16, 4)
    assert (task["cache_read_unreported"], task["cache_write_unreported"]) == (0, 0)
    other = unreported.snapshot()["tasks"]["mission.run"]
    assert (other["cache_read_tokens"], other["cache_read_unreported"]) == (0, 1)


# --- per-service-class metrics (#161) -------------------------------------------------------


def _s1_request(question: str = "q") -> AskRequest:
    """A System-1 ask: the closed-option shape is what makes it one (``ports.service``)."""
    return replace(_request(question), shape=OptionsShape(("attend", "ignore")))


def _s2_request(question: str = "q") -> AskRequest:
    """A System-2 ask: no closed choice, and no task the service-class list names."""
    return replace(_request(question), task=Task.INGEST_EXTRACT.value, shape=TextShape())


class _Priced:
    """Answers any shape, reporting the usage it was given (so cost can be known or not)."""

    def __init__(self, usage: Usage) -> None:
        self._usage = usage

    @property
    def name(self) -> str:
        return "priced"

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await FakeAgent({}, clock=lambda: FIXED_TIME).ask(request)
        return replace(answer, usage=self._usage)


def test_the_classes_split_asks_and_latency_by_service_class() -> None:
    """#161: the same take, read per class — by the request's shape or, for the gate, its task."""
    tally = TallyAgent(FakeAgent({}, clock=lambda: FIXED_TIME))
    asyncio.run(tally.ask(_s2_request()))
    asyncio.run(tally.ask(_s1_request()))
    asyncio.run(tally.ask(_s1_request()))
    # The Ingestor's gate keeps its JSON answer and counts as System 1 by task (#154).
    asyncio.run(tally.ask(_request()))
    classes = tally.snapshot()["classes"]
    assert (classes["system1"]["asks"], classes["system1"]["calls"]) == (3, 3)
    assert (classes["system2"]["asks"], classes["system2"]["calls"]) == (1, 1)
    assert classes["system1"]["reasks"] == 0
    assert classes["system1"]["mean_latency_ms"] is not None
    assert classes["system2"]["mean_latency_ms"] is not None
    # No runtime agent is bound, so a fallback was never measurable: unknown, not zero.
    assert classes["system1"]["fallbacks"] is None
    assert classes["system1"]["fallback_rate"] is None


def test_failures_and_refusals_are_counted_in_their_own_class() -> None:
    """A refused System-1 ask leaves the System-2 row untouched, and vice versa."""
    tally = TallyAgent(
        ClearedAgent(FakeAgent({}, clock=lambda: FIXED_TIME), EngineTrust.of(TrustLevel.CLOUD))
    )
    with pytest.raises(NotClearedError):
        asyncio.run(tally.ask(_s1_request()))
    # Stamped ``general`` only, so the cloud engine is cleared for it (ADR-0033).
    asyncio.run(
        tally.ask(
            replace(
                _s2_request(),
                sensitivity=frozenset({"general"}),
                context=(ContextBlock("NOW", '"t"', sensitivity=frozenset({"general"})),),
            )
        )
    )
    classes = tally.snapshot()["classes"]
    assert classes["system1"]["asks"] == 0
    assert classes["system1"]["refusals"] == 1
    assert classes["system1"]["failures"] == {"transient": 0, "permanent": 1}
    assert classes["system1"]["mean_latency_ms"] is None
    assert classes["system2"]["asks"] == 1
    assert classes["system2"]["refusals"] == 0
    assert classes["system2"]["failures"] == {"transient": 0, "permanent": 0}


def test_a_class_cost_is_summed_and_unknown_stays_null() -> None:
    """A provider-reported cost sums per class; one unknown answer makes it unknown (#161)."""
    known = TallyAgent(_Priced(Usage(cost_usd=0.25, cost_known=True)))
    asyncio.run(known.ask(_s2_request()))
    asyncio.run(known.ask(_s1_request()))
    asyncio.run(known.ask(_s1_request()))
    classes = known.snapshot()["classes"]
    assert classes["system1"]["cost_usd"] == 0.5
    assert classes["system2"]["cost_usd"] == 0.25
    unknown = TallyAgent(_Priced(Usage(input_tokens=1, output_tokens=1)))
    asyncio.run(unknown.ask(_s1_request()))
    assert unknown.snapshot()["classes"]["system1"]["cost_usd"] is None


def test_a_reported_fallback_counts_in_its_class_and_sets_the_rate() -> None:
    """The runtime reports a fallback; the tally above it could not have seen one (#161)."""
    tally = TallyAgent(FakeAgent({}, clock=lambda: FIXED_TIME))
    tally.observe_fallbacks()
    asyncio.run(tally.ask(_s1_request()))
    asyncio.run(tally.ask(_s1_request()))
    tally.note_fallback(ServiceClass.SYSTEM1)
    classes = tally.snapshot()["classes"]
    assert classes["system1"]["fallbacks"] == 1
    assert classes["system1"]["fallback_rate"] == 0.5
    assert classes["system2"]["fallbacks"] == 0
    # Observed but never asked at that class: there is no rate to report.
    assert classes["system2"]["fallback_rate"] is None


def test_a_fallback_route_that_goes_away_reports_null_again() -> None:
    """#161 F1: a System-1 slot cleared later turns the measurement off, never to a zero."""
    tally = TallyAgent(FakeAgent({}, clock=lambda: FIXED_TIME))
    tally.observe_fallbacks()
    asyncio.run(tally.ask(_s1_request()))
    assert tally.snapshot()["classes"]["system1"]["fallbacks"] == 0
    tally.observe_fallbacks(False)
    classes = tally.snapshot()["classes"]
    assert classes["system1"]["fallbacks"] is None
    assert classes["system2"]["fallbacks"] is None
