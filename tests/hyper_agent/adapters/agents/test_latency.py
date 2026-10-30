"""#773 B12: the local leg's own observed latency, and the deadline filter it feeds.

The §20 case this file carries by name: B12 (p95, cold start or memory pressure makes the local
model unsuitable, and the turn goes to the API immediately instead of waiting out the bound).
What is proved here is the arithmetic and the refusal: nearest-rank percentiles, the sample floor,
the strict comparison, the window, that nothing is claimed from too little data, and that the window
belongs to one engine - a leg that was too slow for one model says nothing about the next one
(§20 E04), so `retarget` empties it when the identity changes and leaves it alone when it does not.
Two more rules belong to this window since #2116: a sample older than ``SPAN_MAX_AGE_SECONDS`` stops
counting, because while the filter keeps the leg out no new sample arrives to age the old ones out;
and a span is the *inference*, reported by the client from where it acquired the local slot, so a
send that queued behind another is not recorded as a slow engine. What is *not* proved is memory
pressure, which has no signal in this build, and the cold start as a separate measurement - it is
only ever inside a span.

Offline: no clock, no engine and no socket is involved; these are numbers a caller passes in.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ppma.hyper_agent.adapters.agents.latency import (
    MIN_SPANS,
    P95_FRACTION,
    SPAN_MAX_AGE_SECONDS,
    SPAN_WINDOW,
    LocalSpans,
    note_inference,
    observing,
    over_slice,
    p95,
    percentile,
    timed_send,
)
from ppma.hyper_agent.ports.types import EngineIdentity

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


# --- a window with an age, and a span that ends where the inference ends (#2116) -------------


def test_a_sample_stops_being_evidence_once_it_is_old_enough() -> None:
    """#2116: the filter cannot be permanent, because nothing arrives while it is on.

    A leg that measured slow keeps the local leg out of every ask, so no new send happens and no
    new sample arrives to age the old ones out: before the age, an engine that recovered on its own
    stayed excluded for the life of the process. Past ``SPAN_MAX_AGE_SECONDS`` the samples stop
    counting, the fresh count falls below the floor and the leg is a candidate again.
    """
    now = [datetime(2026, 10, 30, 12, 0, tzinfo=UTC)]
    spans = LocalSpans(clock=lambda: now[0])
    for _ in range(MIN_SPANS):
        spans.record(90.0)
    assert spans.over_slice(15.0) is True

    now[0] += timedelta(seconds=SPAN_MAX_AGE_SECONDS - 1)
    assert spans.over_slice(15.0) is True, "still inside the age, so still evidence"

    now[0] += timedelta(seconds=2)
    assert spans.fresh() == ()
    assert spans.over_slice(15.0) is False, "an old sample makes no claim about the engine now"


def test_a_window_without_a_clock_never_ages_its_samples() -> None:
    # A record made without a time is counted: the caller chose not to age this window, and
    # "I did not record when" must not read as "that send is too old".
    spans = LocalSpans()
    for _ in range(MIN_SPANS):
        spans.record(90.0)
    assert spans.fresh(datetime(2030, 1, 1, tzinfo=UTC)) == (90.0,) * MIN_SPANS
    assert spans.over_slice(15.0) is True


def test_a_stamped_sample_ages_from_when_it_was_taken() -> None:
    taken = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    spans = LocalSpans(clock=lambda: taken + timedelta(hours=1))
    spans.record(90.0, at=taken)
    assert spans.fresh() == (), "the window's own clock is an hour later than the sample"
    spans.record(90.0)
    assert spans.fresh() == (90.0,)


def test_the_clients_inference_time_wins_over_the_whole_send() -> None:
    """#2116: the span is the inference, not the wait for the serialized local slot.

    ``LocalInferenceSlot`` lets one send at a time, so a send that queued behind a converse reply
    was not slow - the engine was busy. The client measures from the slot and reports it; the router
    times the whole send only as a fallback.
    """
    spans = LocalSpans()
    ticks = [0.0]
    start = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return start + timedelta(seconds=ticks[0])

    with observing(spans) as scope, timed_send(spans, clock):
        ticks[0] = 30.0  # queued behind another send
        assert note_inference(3.0) is True
        ticks[0] = 33.0
    assert spans.values() == (3.0,), "the queue wait is not charged to the engine"
    assert scope.recorded is True


def test_a_send_whose_client_reports_nothing_is_timed_as_a_whole() -> None:
    spans = LocalSpans()
    ticks = [0.0]
    start = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return start + timedelta(seconds=ticks[0])

    with observing(spans) as scope, timed_send(spans, clock):
        ticks[0] = 4.0
    assert spans.values() == (4.0,)
    assert scope.recorded is False


def test_a_send_outside_a_scope_is_not_measured() -> None:
    # A background ask and a direct client call are not offers; timing them would let a caller who
    # never asked the router about speed decide the filter for the asks that do.
    spans = LocalSpans()
    with timed_send(spans, lambda: datetime(2026, 10, 30, 12, 0, tzinfo=UTC)):
        pass
    assert spans.values() == ()
    assert note_inference(5.0) is False
