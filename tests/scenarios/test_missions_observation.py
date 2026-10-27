"""The Weekly missions evidence names the engine's own failure, not just a count (#1284)."""

from dataclasses import dataclass

import pytest

from ppma.hyper_agent.ports.harness import DispatchOutcome
from ppma.hyper_agent.ports.tasks import Task
from tests.scenarios.missions_observation import assert_one_completed_real_ask


@dataclass(frozen=True)
class _Request:
    task: Task


class _Counter:
    """The subset of the live ``Counting`` wrapper the cadence assertion reads."""

    def __init__(
        self, *, started: int = 1, failed: int = 0, answered: int = 1, task: Task = Task.MISSION_RUN
    ) -> None:
        self.started = started
        self.failed = failed
        self.requests = [_Request(task) for _ in range(answered)]


class _Result:
    """The subset of the harness's ``DispatchResult`` the cadence assertion reads."""

    def __init__(
        self,
        *,
        outcome: DispatchOutcome = DispatchOutcome.COMPLETED,
        log: str = "",
        report: str = "A short brief.",
    ) -> None:
        self.outcome = outcome
        self.log = log
        self.report = report


def test_one_answered_completed_ask_is_evidence() -> None:
    assert_one_completed_real_ask(_Counter(), [_Result()])


def test_a_failed_ask_names_the_engine_error_instead_of_a_bare_count() -> None:
    counter = _Counter(started=1, failed=1, answered=0)
    result = _Result(outcome=DispatchOutcome.FAILED, log="InferenceError: gateway refused\n")
    with pytest.raises(AssertionError) as raised:
        assert_one_completed_real_ask(counter, [result])
    message = str(raised.value)
    assert "engine_error=InferenceError: gateway refused" in message
    assert "failed_asks=1" in message
    assert "list index out of range" not in message


def test_a_spend_refusal_is_reported_with_its_own_outcome() -> None:
    counter = _Counter(failed=1, answered=0)
    result = _Result(outcome=DispatchOutcome.BUDGET_EXCEEDED, log="BudgetExhaustedError: cap")
    with pytest.raises(AssertionError, match="outcome=budget_exceeded") as raised:
        assert_one_completed_real_ask(counter, [result])
    assert "BudgetExhaustedError: cap" in str(raised.value)


def test_an_ask_the_policy_never_answered_keeps_the_attempt_counts() -> None:
    counter = _Counter(started=2, failed=2, answered=0)
    with pytest.raises(AssertionError, match=r"attempts=2 answered=0 .*failed_asks=2"):
        assert_one_completed_real_ask(counter, [_Result(outcome=DispatchOutcome.TIMED_OUT)])


def test_a_missing_harness_result_is_not_a_pass() -> None:
    with pytest.raises(AssertionError, match="harness_results=0"):
        assert_one_completed_real_ask(_Counter(), [])


def test_a_retried_ask_is_judged_by_how_the_mission_ended() -> None:
    retried = [_Result(outcome=DispatchOutcome.FAILED, log="InferenceError: 429"), _Result()]
    assert_one_completed_real_ask(_Counter(started=2, failed=1), retried)
    with pytest.raises(AssertionError, match="engine_error=InferenceError: 503"):
        assert_one_completed_real_ask(
            _Counter(),
            [_Result(), _Result(outcome=DispatchOutcome.FAILED, log="InferenceError: 503")],
        )


def test_a_completed_ask_with_an_empty_report_is_not_a_pass() -> None:
    with pytest.raises(AssertionError, match="reported nothing"):
        assert_one_completed_real_ask(_Counter(), [_Result(report="  \n")])


def test_a_different_ask_is_not_the_mission_ask() -> None:
    counter = _Counter(task=Task.INGEST_GATE)
    with pytest.raises(AssertionError, match="answered a different ask"):
        assert_one_completed_real_ask(counter, [_Result()])
