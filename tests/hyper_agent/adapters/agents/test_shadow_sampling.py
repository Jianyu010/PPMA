"""The shadow sampler's draw: stable per request, at a recorded rate (#773 §18.1)."""

import pytest

from ppma.hyper_agent.adapters.agents.shadow_sampling import (
    WARMUP_PAIRS,
    SampleWindow,
    SkipReason,
    decide,
    unit_interval,
)
from ppma.hyper_agent.ports.settings import ShadowSettings


def _settings(*, enabled: bool = True, warmup: float = 1.0, steady: float = 0.1) -> ShadowSettings:
    return ShadowSettings(enabled=enabled, warmup_sample_rate=warmup, steady_sample_rate=steady)


def test_the_draw_is_a_fixed_number_for_a_request_and_cohort() -> None:
    """A golden value: a restart, another process or a Python upgrade must not resample.

    ``hash()`` would fail this — it is salted per process — so the test pins the digest itself.
    """
    assert unit_interval("01J0REQUEST", "cohort-a") == pytest.approx(0.3115003335695766)
    assert unit_interval("01J0REQUEST", "cohort-a") == unit_interval("01J0REQUEST", "cohort-a")


def test_another_cohort_draws_another_number() -> None:
    """The seed re-rolls the cohort, so two evaluations do not sample the same requests."""
    values = {unit_interval("01J0REQUEST", seed) for seed in ("cohort-a", "cohort-b", "cohort-c")}
    assert len(values) == 3


def test_the_draw_stays_inside_the_unit_interval() -> None:
    draws = [unit_interval(f"01J{i:05d}", "cohort-a") for i in range(2000)]
    assert all(0.0 <= draw < 1.0 for draw in draws)
    assert len(set(draws)) == len(draws)


def test_warmup_asks_every_request_while_there_is_nothing_to_compare() -> None:
    decision = decide("01J1", cohort_seed="a", settings=_settings(warmup=1.0), pairs_collected=0)
    assert decision.sampled
    assert decision.probability == 1.0
    assert decision.window is SampleWindow.WARMUP
    assert decision.skipped_reason is None


def test_a_settled_cohort_samples_roughly_the_steady_rate() -> None:
    """The draw is uniform, so ten per cent of a batch is ten per cent of it, not most of it."""
    settings = _settings(steady=0.1)
    sampled = sum(
        decide(
            f"01J{i:05d}", cohort_seed="a", settings=settings, pairs_collected=WARMUP_PAIRS
        ).sampled
        for i in range(4000)
    )
    assert 320 <= sampled <= 480
    assert all(
        decide(
            f"01J{i:05d}", cohort_seed="a", settings=settings, pairs_collected=WARMUP_PAIRS
        ).window
        is SampleWindow.STEADY
        for i in range(5)
    )


def test_the_decision_records_the_rate_in_force() -> None:
    """A report divides by this number, so it is the rate used, not a constant."""
    warm = decide("01J1", cohort_seed="a", settings=_settings(warmup=0.5), pairs_collected=0)
    steady = decide(
        "01J1", cohort_seed="a", settings=_settings(steady=0.25), pairs_collected=WARMUP_PAIRS
    )
    assert warm.probability == 0.5
    assert steady.probability == 0.25


def test_the_switch_off_skips_every_request_and_says_so() -> None:
    decision = decide("01J1", cohort_seed="a", settings=_settings(enabled=False), pairs_collected=0)
    assert not decision.sampled
    assert decision.probability == 0.0
    assert decision.skipped_reason is SkipReason.SWITCHED_OFF


def test_no_local_engine_is_its_own_skip_reason() -> None:
    """No engine to shadow on must not read as not drawn: the two mean different things."""
    decision = decide(
        "01J1",
        cohort_seed="a",
        settings=_settings(),
        pairs_collected=0,
        local_attached=False,
    )
    assert not decision.sampled
    assert decision.probability == 0.0
    assert decision.skipped_reason is SkipReason.NO_LOCAL


def test_a_zero_rate_draws_nothing_and_is_not_reported_as_switched_off() -> None:
    """Rate 0 with the learning on is a deliberate "collect none", not the owner's switch."""
    decision = decide("01J1", cohort_seed="a", settings=_settings(warmup=0.0), pairs_collected=0)
    assert not decision.sampled
    assert decision.probability == 0.0
    assert decision.skipped_reason is SkipReason.NOT_DRAWN


def test_a_skipped_request_is_not_drawn_again_by_a_retry() -> None:
    """Same id, same seed, same verdict — a retry cannot promote itself into a sample."""
    settings = _settings(warmup=0.5)
    first = decide("01J7", cohort_seed="a", settings=settings, pairs_collected=0)
    again = decide("01J7", cohort_seed="a", settings=settings, pairs_collected=0)
    assert first == again
