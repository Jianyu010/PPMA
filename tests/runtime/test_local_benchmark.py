"""What an install test means, judged without a socket or a daemon (#773 §8.4, D13, D14).

The rules here are the ones a wrong answer would quietly break: a missing token count must not read
as a passed cap, a slow model must not read as a broken one, and no check may ever carry the owner's
own words. Every case is a measurement the build can actually receive.
"""

from __future__ import annotations

import inspect

import pytest

from ppma.hyper_agent.ports.local_benchmark import (
    BenchmarkProfile,
    BenchmarkVerdict,
    CheckOutcome,
    CheckResult,
    Measurement,
    MemoryPressure,
    SyntheticAsk,
    SyntheticCheck,
)
from ppma.hyper_agent.ports.local_runtime import LocalRuntimeError
from ppma.runtime.local_benchmark import (
    TRUNCATION_TOKENS,
    WARM_TARGET_SECONDS,
    WINDOW_FILLER,
    BenchmarkRun,
    plan,
)


def _ask(check: SyntheticCheck) -> SyntheticAsk:
    return next(ask for ask in plan() if ask.check is check)


def _measurement(seconds: float = 0.2, **fields: object) -> Measurement:
    return Measurement.model_validate({"seconds": seconds, **fields})


def _healthy(check: SyntheticCheck, *, cold: bool) -> Measurement:
    """What a model that can do this job answers, as measured on llama3.2:3b."""
    if check is SyntheticCheck.TEXT:
        return _measurement(
            text="Paris",
            seconds=1.1 if cold else 0.21,
            prompt_tokens=32,
            output_tokens=2,
            load_seconds=1.0 if cold else 0.01,
        )
    if check is SyntheticCheck.JSON:
        return _measurement(
            text='{"status": "ok", "count": 2}', seconds=0.43, prompt_tokens=48, output_tokens=12
        )
    if check is SyntheticCheck.TRUNCATION:
        return _measurement(
            text="1\n2\n3",
            seconds=0.48,
            prompt_tokens=40,
            output_tokens=TRUNCATION_TOKENS,
            stopped_at_token_cap=True,
        )
    return _measurement(text="70", seconds=2.32, prompt_tokens=1141, output_tokens=1)


def _run(
    by_check: dict[SyntheticCheck, Measurement] | None = None,
    *,
    text_seconds: tuple[float, float] | None = None,
) -> BenchmarkRun:
    """A run whose every check answered healthily, with the named ones overridden."""
    run = BenchmarkRun()
    cold_done = False
    for ask in run.asks():
        cold = ask.check is SyntheticCheck.TEXT and not cold_done
        if ask.check is SyntheticCheck.TEXT:
            cold_done = True
        base = (by_check or {}).get(ask.check) or _healthy(ask.check, cold=cold)
        if text_seconds is not None and ask.check is SyntheticCheck.TEXT:
            index = 0 if cold else 1
            base = base.model_copy(update={"seconds": text_seconds[index]})
        run.record(ask, base)
    return run


def _stopped_at(which: SyntheticCheck, error: LocalRuntimeError) -> BenchmarkRun:
    """A run that answered every check before ``which`` and then failed on it."""
    run = BenchmarkRun()
    cold_done = False
    for ask in run.asks():
        if ask.check is which:
            run.record_failure(ask, error)
            return run
        cold = ask.check is SyntheticCheck.TEXT and not cold_done
        if ask.check is SyntheticCheck.TEXT:
            cold_done = True
        run.record(ask, _healthy(ask.check, cold=cold))
    raise AssertionError(f"the plan has no {which} check")


def _found(
    profile: BenchmarkProfile, which: SyntheticCheck, *, cold: bool | None = None
) -> CheckResult:
    """One check's result, asserted present: a test that names a check means it ran."""
    result = profile.check(which, cold=cold)
    assert result is not None
    return result


# ------------------------------------------------------------------ what gets asked (§8.4, D14)


def test_the_plan_cannot_be_handed_anything_of_the_owners() -> None:
    """D14: the install test is synthetic because nothing can be passed in, not because it is not.

    The planner takes no argument at all, so there is no place for an entry, an event or a
    question of the owner's to enter it; a later change that added one has to delete this test
    rather than quietly widen what a probe sends.
    """
    assert inspect.signature(plan).parameters == {}
    assert plan() == plan()


def test_the_plan_asks_four_kinds_of_question_and_the_short_one_twice() -> None:
    """Four different claims need four different questions; two timings need the same one twice."""
    assert [ask.check for ask in plan()] == [
        SyntheticCheck.TEXT,
        SyntheticCheck.TEXT,
        SyntheticCheck.JSON,
        SyntheticCheck.TRUNCATION,
        SyntheticCheck.WINDOW,
    ]


def test_every_cap_is_small_because_a_check_is_not_a_conversation() -> None:
    assert all(0 < ask.max_tokens <= 64 for ask in plan())


def test_the_long_input_is_synthetic_filler_and_still_a_real_prompt() -> None:
    """D14: the window check must read like a prompt without containing anything the owner wrote."""
    ask = _ask(SyntheticCheck.WINDOW)
    assert ask.prompt.startswith(WINDOW_FILLER)
    assert "fox" in ask.prompt
    assert len(ask.prompt) > 4_000


def test_only_the_json_check_asks_for_a_json_document() -> None:
    assert [ask.check for ask in plan() if ask.json_object] == [SyntheticCheck.JSON]


# ------------------------------------------------------------------ what an answer shows


def test_the_first_check_is_marked_cold_and_the_second_is_not() -> None:
    """The first call loads the weights, so which one it was has to survive into the record."""
    texts = [result for result in _run().profile().checks if result.check is SyntheticCheck.TEXT]
    assert [result.cold for result in texts] == [True, False]


def test_both_short_answers_become_the_two_timings() -> None:
    profile = _run(text_seconds=(9.0, 0.4)).profile()
    assert profile.cold_seconds == pytest.approx(9.0)
    assert profile.warm_seconds == pytest.approx(0.4)


def test_a_blank_short_answer_is_refused() -> None:
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.TEXT), _measurement(text="   ", seconds=0.4))
    assert _found(run.profile(), SyntheticCheck.TEXT).outcome is CheckOutcome.REFUSED


def test_a_blank_answer_the_cap_cut_is_told_apart_from_a_blank_one() -> None:
    """Measured on qwen3:4b: the whole budget went to reasoning and nothing was said."""
    run = BenchmarkRun()
    run.record(
        _ask(SyntheticCheck.TEXT),
        _measurement(text="", seconds=4.7, output_tokens=16, stopped_at_token_cap=True),
    )
    detail = _found(run.profile(), SyntheticCheck.TEXT).detail or ""
    assert "cut it off" in detail


def test_a_bare_json_object_is_an_answer() -> None:
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.JSON), _measurement(text='{"status": "ok", "count": 2}'))
    assert _found(run.profile(), SyntheticCheck.JSON).outcome is CheckOutcome.ANSWERED


def test_a_fenced_json_object_still_counts_as_one() -> None:
    """A model that wraps its object in a code fence has still answered the shape asked for."""
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.JSON), _measurement(text='```json\n{"status": "ok"}\n```'))
    assert _found(run.profile(), SyntheticCheck.JSON).outcome is CheckOutcome.ANSWERED


def test_prose_where_an_object_was_asked_for_is_refused_without_quoting_it() -> None:
    """The record says what went wrong, never what the model said: an answer is not diagnostics."""
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.JSON), _measurement(text="I would rather not, thank you"))
    result = _found(run.profile(), SyntheticCheck.JSON)
    assert result.outcome is CheckOutcome.REFUSED
    assert "I would rather" not in (result.detail or "")


def test_a_cap_that_was_enforced_and_reported_is_what_the_check_wants() -> None:
    run = BenchmarkRun()
    run.record(
        _ask(SyntheticCheck.TRUNCATION),
        _measurement(text="1\n2\n", output_tokens=TRUNCATION_TOKENS, stopped_at_token_cap=True),
    )
    assert _found(run.profile(), SyntheticCheck.TRUNCATION).outcome is CheckOutcome.ANSWERED


def test_writing_past_the_cap_is_a_refusal() -> None:
    """A runtime that ignores the cap lets a reply run away: a real defect, not a nit."""
    run = BenchmarkRun()
    run.record(
        _ask(SyntheticCheck.TRUNCATION),
        _measurement(text="1\n2", output_tokens=400, stopped_at_token_cap=False),
    )
    result = _found(run.profile(), SyntheticCheck.TRUNCATION)
    assert result.outcome is CheckOutcome.REFUSED
    assert "past the answer-length cap" in (result.detail or "")


def test_a_runtime_that_does_not_report_the_cut_is_unproven() -> None:
    """No token count and no reason is missing evidence, never evidence the cap held."""
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.TRUNCATION), _measurement(text="1\n2"))
    assert _found(run.profile(), SyntheticCheck.TRUNCATION).outcome is CheckOutcome.UNPROVEN


def test_a_long_input_records_how_much_it_read() -> None:
    run = BenchmarkRun()
    run.record(_ask(SyntheticCheck.WINDOW), _measurement(text="70", prompt_tokens=1141))
    assert _found(run.profile(), SyntheticCheck.WINDOW).prompt_tokens == 1141


# ------------------------------------------------------------------ what the profile says


def test_a_healthy_run_is_ready_and_has_nothing_to_advise() -> None:
    profile = _run().profile()
    assert profile.verdict is BenchmarkVerdict.READY
    assert profile.advice is None
    assert profile.memory is MemoryPressure.NONE_OBSERVED


def test_a_model_that_answered_nothing_to_the_long_input_does_not_become_ready() -> None:
    """D13: a model that cannot take a real input is not a working local engine."""
    profile = _run({SyntheticCheck.WINDOW: _measurement(text="")}).profile()
    assert profile.verdict is BenchmarkVerdict.UNSUITABLE
    assert "lighter model" in (profile.advice or "")


def test_a_warm_answer_past_the_target_is_slow_not_broken() -> None:
    """The install still finishes: the profile recommends, it never downloads for the owner."""
    profile = _run(text_seconds=(1.1, WARM_TARGET_SECONDS + 5.0)).profile()
    assert profile.verdict is BenchmarkVerdict.SLOW
    assert "lighter model" in (profile.advice or "")
    assert "only if you choose it" in (profile.advice or "")


def test_a_cold_answer_slower_than_the_warm_one_is_still_ready() -> None:
    """A cold start is a reason to serve the first reply from the API, not a failed install."""
    profile = _run(text_seconds=(45.0, 0.4)).profile()
    assert profile.cold_seconds == pytest.approx(45.0)
    assert profile.verdict is BenchmarkVerdict.READY


def test_one_word_answers_that_use_the_whole_budget_limit_the_install() -> None:
    """Measured on qwen3:4b: every reply would spend its budget thinking before answering."""
    thinking = _measurement(text="Hmm", output_tokens=16, stopped_at_token_cap=True)
    profile = _run({SyntheticCheck.TEXT: thinking}).profile()
    assert profile.verdict is BenchmarkVerdict.LIMITED
    assert "thinking" in (profile.advice or "")


def test_prose_instead_of_json_limits_the_install() -> None:
    profile = _run({SyntheticCheck.JSON: _measurement(text="sure thing")}).profile()
    assert profile.verdict is BenchmarkVerdict.LIMITED
    assert "JSON" in (profile.advice or "")
    # A wrong answer shape is not evidence about weight, so the advice names another model rather
    # than a lighter one (D13 names a lighter model for the resource-shaped failures only).
    assert "Another model may suit this machine better" in (profile.advice or "")
    assert "lighter" not in (profile.advice or "")


def test_a_cap_this_runtime_never_describes_limits_the_install() -> None:
    profile = _run({SyntheticCheck.TRUNCATION: _measurement(text="1\n2")}).profile()
    assert profile.verdict is BenchmarkVerdict.LIMITED
    assert "unproven" in (profile.advice or "")


def test_a_runtime_that_names_memory_is_quoted_and_the_install_stops() -> None:
    profile = _stopped_at(
        SyntheticCheck.WINDOW,
        LocalRuntimeError("the local runtime answered HTTP 500: out of memory"),
    ).profile()
    assert profile.memory is MemoryPressure.NAMED_BY_RUNTIME
    assert profile.verdict is BenchmarkVerdict.UNSUITABLE
    assert _found(profile, SyntheticCheck.WINDOW).outcome is CheckOutcome.FAILED


def test_a_service_that_went_away_mid_run_is_told_apart_from_a_refusal() -> None:
    """How a killed model process looks from outside: the connection, not the daemon, failed."""
    run = _stopped_at(
        SyntheticCheck.WINDOW,
        LocalRuntimeError("the local runtime is not reachable", unreachable=True),
    )
    assert run.profile().memory is MemoryPressure.SERVICE_LOST


def test_a_failure_this_build_cannot_explain_is_not_read_as_memory_being_fine() -> None:
    run = _stopped_at(SyntheticCheck.WINDOW, LocalRuntimeError("the daemon said no"))
    assert run.profile().memory is MemoryPressure.UNKNOWN


def test_a_run_that_recorded_nothing_claims_nothing() -> None:
    profile = BenchmarkRun().profile()
    assert profile.verdict is BenchmarkVerdict.UNSUITABLE
    assert profile.memory is MemoryPressure.UNKNOWN
    assert profile.cold_seconds is None
    assert profile.warm_seconds is None


def test_the_record_says_which_check_did_not_complete() -> None:
    run = _stopped_at(
        SyntheticCheck.WINDOW, LocalRuntimeError("the local runtime answered HTTP 500")
    )
    sentence = run.sentence()
    assert "long-input" in sentence
    assert "HTTP 500" in sentence


def test_a_failure_message_is_bounded_before_it_reaches_the_record() -> None:
    """A runtime's message is the owner's screen, not a log: it gets one clipped line."""
    run = BenchmarkRun()
    run.record_failure(_ask(SyntheticCheck.TEXT), LocalRuntimeError("x" * 900))
    assert len(_found(run.profile(), SyntheticCheck.TEXT).detail or "") <= 160


def test_the_run_walks_its_asks_in_order_and_then_stops_asking() -> None:
    """What the runner asks for next comes from what was recorded, so no check is skipped."""
    run = BenchmarkRun()
    seen: list[SyntheticCheck] = []
    while (ask := run.next_ask()) is not None:
        run.record(ask, _healthy(ask.check, cold=not seen))
        seen.append(ask.check)
    assert seen == [ask.check for ask in plan()]
    assert run.next_ask() is None
