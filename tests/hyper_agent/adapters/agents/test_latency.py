"""#773 B12: the local leg's own observed latency, and the deadline filter it feeds.

The §20 case this file carries by name: B12 (p95, cold start or memory pressure makes the local
model unsuitable, and the turn goes to the API immediately instead of waiting out the bound).
What is proved here is the arithmetic and the refusal: nearest-rank percentiles, the sample floor,
the strict comparison, the window, and that nothing is claimed from too little data. What is *not*
proved is memory pressure, which has no signal in this build, and the cold start as a separate
measurement - it is only ever inside a span, because a span is a whole send.

Offline: no clock, no engine and no socket is involved; these are numbers a caller passes in.
"""

from __future__ import annotations

import pytest

from ppma.hyper_agent.adapters.agents.latency import (
    MIN_SPANS,
    P95_FRACTION,
    SPAN_WINDOW,
    LocalSpans,
    over_slice,
    p95,
    percentile,
)


def test_the_percentile_is_the_nearest_rank_so_every_answer_is_a_measured_send() -> None:
    # 1..20: the 95th percentile of twenty samples is the nineteenth, i.e. 19.0 - a duration that
    # was measured, not the 19.05 an interpolated percentile would report.
    assert p95([float(value) for value in range(1, 21)]) == 19.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.0
    assert percentile([5.0], P95_FRACTION) == 5.0


def test_an_empty_sample_has_no_percentile_rather_than_a_zero() -> None:
    assert p95([]) is None
    assert percentile([], 0.95) is None


def test_the_sample_floor_keeps_one_bad_answer_from_condemning_the_leg() -> None:
    slow = [90.0] * (MIN_SPANS - 1)
    assert over_slice(slow, 15.0) is False
    assert over_slice([*slow, 90.0], 15.0) is True


def test_a_p95_exactly_at_the_slice_still_fits() -> None:
    # An answer that arrives on the boundary still arrives, so the comparison is strict.
    assert over_slice([15.0] * MIN_SPANS, 15.0) is False
    assert over_slice([15.5] * MIN_SPANS, 15.0) is True


def test_nothing_observed_filters_nothing() -> None:
    assert over_slice([], 0.1) is False


def test_the_window_forgets_older_sends() -> None:
    spans = LocalSpans()
    for _ in range(SPAN_WINDOW + 5):
        spans.record(40.0)
    assert len(spans) == SPAN_WINDOW
    spans = LocalSpans(window=3)
    for value in (1.0, 2.0, 3.0, 4.0):
        spans.record(value)
    assert spans.values() == (2.0, 3.0, 4.0)


def test_a_clock_that_went_backwards_is_not_a_span() -> None:
    spans = LocalSpans()
    spans.record(-1.0)
    assert spans.values() == ()


def test_the_window_needs_at_least_one_slot() -> None:
    with pytest.raises(ValueError, match="at least one observation"):
        LocalSpans(window=0)


def test_the_window_answers_the_same_question_as_the_function() -> None:
    spans = LocalSpans()
    for _ in range(MIN_SPANS):
        spans.record(90.0)
    assert spans.over_slice(15.0) is True
    assert spans.over_slice(120.0) is False
