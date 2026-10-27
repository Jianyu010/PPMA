"""#773 B12: the local leg's own observed latency, and the deadline filter it feeds.

The §20 case this file carries by name: B12 (p95, cold start or memory pressure makes the local
model unsuitable, and the turn goes to the API immediately instead of waiting out the bound).
What is proved here is the arithmetic and the refusal: nearest-rank percentiles, the sample floor,
the strict comparison, the window, that nothing is claimed from too little data, and that the window
belongs to one engine - a leg that was too slow for one model says nothing about the next one
(§20 E04), so `retarget` empties it when the identity changes and leaves it alone when it does not.
What is *not* proved is memory pressure, which has no signal in this build, and the cold start as a
separate measurement - it is only ever inside a span, because a span is a whole send.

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
from ppma.hyper_agent.ports.shadow_pair import EngineIdentity

_ENGINE_A = EngineIdentity(provider="ollama", model="qwen3:4b", digest="sha256:aaaa")
_ENGINE_B = EngineIdentity(provider="ollama", model="qwen3:0.6b", digest="sha256:b0b0")
# The same tag built again is another engine: the weights changed under the name, so what the
# old build's sends measured does not describe this one.
_ENGINE_A_OTHER_BUILD = EngineIdentity(provider="ollama", model="qwen3:4b", digest="sha256:cccc")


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


def test_a_first_send_adopts_the_engine_it_was_sent_to() -> None:
    spans = LocalSpans()
    assert spans.identity is None
    assert spans.retarget(_ENGINE_A) is False
    assert spans.identity == _ENGINE_A


def test_a_new_engine_starts_the_window_empty() -> None:
    spans = LocalSpans(identity=_ENGINE_A)
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.over_slice(15.0) is True
    # The old engine was too slow; that is not a fact about this one, so the filter cannot fire
    # for it until it has answered enough itself.
    assert spans.retarget(_ENGINE_B) is True
    assert spans.values() == ()
    assert spans.over_slice(15.0) is False
    assert spans.identity == _ENGINE_B


def test_a_window_nobody_can_attribute_is_not_evidence_for_the_engine_that_asks() -> None:
    # The same direction as a swap: a duration that belongs to no engine named here cannot condemn
    # the one that is about to be measured, so adopting an identity empties it too.
    spans = LocalSpans()
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.over_slice(15.0) is True
    assert spans.retarget(_ENGINE_A) is True
    assert spans.values() == ()
    assert spans.over_slice(15.0) is False


def test_the_same_engine_keeps_its_window() -> None:
    spans = LocalSpans(identity=_ENGINE_A)
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    same = EngineIdentity(provider="ollama", model="qwen3:4b", digest="sha256:aaaa")
    assert spans.retarget(same) is False
    assert len(spans) == MIN_SPANS
    assert spans.over_slice(15.0) is True


def test_a_rebuilt_model_is_another_engine() -> None:
    # Same provider and tag, a different build: the name is not the engine.
    spans = LocalSpans(identity=_ENGINE_A)
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.retarget(_ENGINE_A_OTHER_BUILD) is True
    assert spans.values() == ()


def test_retargeting_to_the_engine_that_already_left_empties_again() -> None:
    # A swap out and back has nothing to inherit: the engine that is back has not answered here.
    spans = LocalSpans(identity=_ENGINE_A)
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.retarget(_ENGINE_B) is True
    for _ in range(MIN_SPANS):
        spans.record(20.0)
    assert spans.retarget(_ENGINE_A) is True
    assert spans.values() == ()
    assert spans.identity == _ENGINE_A


def test_a_runtime_upgrade_over_the_same_weights_is_another_engine() -> None:
    # §20 E04 lists runtime beside model and quantization: the same bytes served by a new build is a
    # change of the software that answered, so the old build's sends are not evidence for it.
    spans = LocalSpans(identity=_ENGINE_A, build="0.32.4")
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.over_slice(15.0) is True
    assert spans.retarget(_ENGINE_A, "0.34.0") is True
    assert spans.values() == ()
    assert spans.build == "0.34.0"
    assert spans.identity == _ENGINE_A


def test_a_build_that_was_never_named_is_not_the_same_build() -> None:
    # None is "not known", not "unchanged": an install that starts naming a build is a change, and a
    # window cannot show the leg is the same under a build it was never told about.
    spans = LocalSpans(identity=_ENGINE_A)
    assert spans.build is None
    for _ in range(MIN_SPANS):
        spans.record(40.0)
    assert spans.retarget(_ENGINE_A, "0.32.4") is True
    assert spans.values() == ()
    assert spans.retarget(_ENGINE_A, "0.32.4") is False
    assert spans.build == "0.32.4"


def test_retargeting_an_empty_window_reports_nothing_dropped() -> None:
    # An engine that never answered has no samples to lose, so the return says "cleared" only
    # when something was actually cleared.
    spans = LocalSpans(identity=_ENGINE_A)
    assert spans.retarget(_ENGINE_B) is False
    assert spans.identity == _ENGINE_B
