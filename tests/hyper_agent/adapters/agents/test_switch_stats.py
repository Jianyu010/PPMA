"""The routing counters and the reason each failed attempt names (#773 §16)."""

from datetime import UTC, datetime

from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats, reason_for
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    NotClearedError,
    TransientInferenceError,
)

NOW = datetime(2026, 10, 23, 9, 0, tzinfo=UTC)


def _stats() -> SwitchStats:
    return SwitchStats(clock=lambda: NOW)


def test_a_fresh_process_counts_nothing() -> None:
    counts = _stats().snapshot()
    assert counts.asks == 0
    assert counts.answered_api == 0
    assert counts.answered_local == 0
    assert counts.switched == 0
    assert counts.not_asked == 0
    assert counts.failed == 0
    assert counts.reasons == {}
    assert counts.last_at is None


def test_an_answer_from_the_first_target_is_not_a_switch() -> None:
    stats = _stats()
    stats.record(first="api", answered="api")
    counts = stats.snapshot()
    assert counts.asks == 1
    assert counts.first_api == 1
    assert counts.answered_api == 1
    assert counts.switched == 0
    assert counts.reasons == {}
    assert counts.last_at == NOW


def test_a_switch_is_counted_with_the_reason_that_caused_it() -> None:
    """The reason belongs to the target that did not answer, so a report can name both sides."""
    stats = _stats()
    stats.record(first="local", answered="api", reason="timeout")
    counts = stats.snapshot()
    assert counts.first_local == 1
    assert counts.answered_api == 1
    assert counts.answered_local == 0
    assert counts.switched == 1
    assert counts.reasons == {"timeout": 1}


def test_no_answer_counts_a_failure_and_keeps_its_reason() -> None:
    stats = _stats()
    stats.record(first="api", answered=None, reason="unreachable")
    counts = stats.snapshot()
    assert counts.failed == 1
    assert counts.answered_api == 0
    assert counts.answered_local == 0
    assert counts.switched == 0
    assert counts.reasons == {"unreachable": 1}


def test_the_counts_show_which_engine_the_dial_tried_first() -> None:
    """The dial's effect is visible without knowing anything about a request's content."""
    stats = _stats()
    stats.record(first="local", answered="local")
    stats.record(first="local", answered="api", reason="timeout")
    stats.record(first="api", answered="api")
    counts = stats.snapshot()
    assert counts.asks == 3
    assert counts.first_local == 2
    assert counts.first_api == 1
    assert counts.answered_local == 1
    assert counts.answered_api == 2
    assert counts.switched == 1


def test_each_snapshot_is_a_copy_that_later_records_do_not_change() -> None:
    stats = _stats()
    stats.record(first="api", answered="api")
    first = stats.snapshot()
    stats.record(first="api", answered=None, reason="error")
    assert first.asks == 1
    assert first.failed == 0
    assert stats.snapshot().asks == 2


def test_a_timeout_is_named_a_timeout_not_a_reachability_problem() -> None:
    """``TimeoutError`` is an ``OSError`` subclass, so the order of these checks matters."""
    assert reason_for(TimeoutError("too slow")) == "timeout"
    assert reason_for(OSError("connection reset")) == "unreachable"


def test_a_clearance_refusal_and_a_spent_bound_keep_their_own_names() -> None:
    assert reason_for(NotClearedError("not cleared")) == "not-cleared"
    assert reason_for(BudgetExhaustedError("no budget")) == "out-of-time"


def test_any_other_switchable_failure_is_a_plain_error() -> None:
    assert reason_for(TransientInferenceError("rate limited")) == "error"


def test_the_last_failure_reason_is_the_most_recent_one_that_failed() -> None:
    """A count per reason says how often; only the last one says what happened just now."""
    stats = _stats()
    stats.record(first="api", answered="api")
    assert stats.snapshot().last_reason is None
    stats.record(first="api", answered="local", reason="timeout")
    stats.record(first="local", answered="api", reason="unreachable")
    counts = stats.snapshot()
    assert counts.last_reason == "unreachable"
    assert counts.reasons == {"timeout": 1, "unreachable": 1}


def test_an_answer_from_the_first_target_does_not_clear_the_last_failure() -> None:
    """The reason describes the last failure, not the last ask: success does not erase evidence."""
    stats = _stats()
    stats.record(first="local", answered="api", reason="timeout")
    stats.record(first="api", answered="api")
    assert stats.snapshot().last_reason == "timeout"


def test_a_filter_is_counted_as_an_ask_the_local_model_was_not_given() -> None:
    """R13: the local leg was dropped before it was sent anything, and the API answered."""
    stats = _stats()
    stats.record(first="local", answered="api", reason="too-large", not_asked=True)
    counts = stats.snapshot()
    assert (counts.switched, counts.not_asked, counts.failed) == (1, 1, 0)


def test_a_filter_is_still_counted_when_the_api_then_failed() -> None:
    """The count cannot be read off ``reasons``: the failure is what that counter keeps."""
    stats = _stats()
    stats.record(first="local", answered=None, reason="timeout", not_asked=True)
    counts = stats.snapshot()
    assert (counts.failed, counts.not_asked, counts.switched) == (1, 1, 0)
    assert counts.reasons == {"timeout": 1}, "the filter before the failure is not in this counter"


def test_a_local_failure_is_not_an_ask_the_local_model_was_not_given() -> None:
    """A switch after a real attempt is the ordinary case, and it stays out of this count."""
    stats = _stats()
    stats.record(first="local", answered="api", reason="timeout")
    counts = stats.snapshot()
    assert (counts.switched, counts.not_asked) == (1, 0)
