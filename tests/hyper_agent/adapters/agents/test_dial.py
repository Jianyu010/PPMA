"""§10.3 point 4: the middle of the dial compares two whole-path forecasts, or starts with the API.

The handoff states the middle position's algorithm as pseudocode and calls its constants versioned
engineering initial values. This file pins the transcription: the doc's own worked example, the tie
rule, the ways the comparison can be refused, and the one monotonicity the doc does promise.

What is checked here is arithmetic and refusal, not routing outcomes. Whether a real install ever
reaches the comparison is the profile's and the price version's business (§20 E04, B14): today it
does not, and ``first_target`` says so with a named reason instead of with a branch that means the
same thing but cannot be read.
"""

from dataclasses import dataclass

import pytest

from ppma.hyper_agent.adapters.agents.dial import (
    REASON_API_CHEAPER,
    REASON_LOCAL_CHEAPER,
    REASON_NO_ANCHOR_BOUND,
    REASON_NO_PRICE_VERSION,
    REASON_NO_SUFFICIENT_PROFILE,
    REASON_TIE_KEEPS_API,
    Forecast,
    dial_risk,
    first_target,
    substitution_risk,
)
from ppma.hyper_agent.adapters.agents.shadow_profile import (
    BLOCKER_NO_COST_ESTIMATE,
    BLOCKER_TOO_FEW_REFERENCES,
    EngineEvidence,
)

_DOC_FORECAST = Forecast(
    api_reference_cost=1.0,
    api_cost_local_first=0.20,
    api_cost_api_first=1.0,
    latency_local_first=10.0,
    latency_api_first=4.0,
    price_version="price-2026-10",
)
"""§10.3's worked example: API-first costs 1 and takes 4 s, local-first 0.20 and 10 s."""


@dataclass(frozen=True, slots=True)
class _Profile:
    """A profile a test states exactly, because a real one cannot bound to 1.0.

    Only the three members the decision reads are here, which is what ``DialEvidence`` is for: the
    tie rule needs ``r_local`` of exactly zero and a Wilson bound never reaches one.
    """

    bound: float | None
    named: tuple[str, ...] = ()

    @property
    def lower_bound(self) -> float | None:
        """The agreement lower bound this profile claims."""
        return self.bound

    def blockers(self) -> tuple[str, ...]:
        """The preconditions this profile says do not hold."""
        return self.named

    def sufficient(self) -> bool:
        """Whether this profile calls itself sufficient."""
        return not self.named


def _agreed(*, references: int = 200, equivalent: int = 190) -> EngineEvidence:
    """A profile that holds every precondition a pair can hold, anchors and rubric aside.

    ``references`` 200 with 190 equivalents puts the Wilson lower bound near 0.910, so the doc's
    ``r_local`` of 0.10 is the anchor bound rather than the agreement bound - which is what makes
    the example's arithmetic reproducible.
    """
    return EngineEvidence(
        key="managed:lmstudio:qwen",
        references=references,
        judged=equivalent,
        equivalent=equivalent,
        anchors=30,
        critical_failures=0,
    )


def test_the_handoffs_worked_example_starts_local_at_25_and_the_api_at_90() -> None:
    """§10.3: with r_local 0.10, s=25 gives J_local 0.3167 and s=90 gives 1.1833 against 1.0333."""
    evidence = _agreed()
    low = first_target(25, evidence=evidence, forecast=_DOC_FORECAST, anchor_lower_bound=0.90)
    high = first_target(90, evidence=evidence, forecast=_DOC_FORECAST, anchor_lower_bound=0.90)

    assert substitution_risk(evidence.lower_bound or 0.0, 0.90) == pytest.approx(0.10)
    assert low.target == "local"
    assert low.reason == REASON_LOCAL_CHEAPER
    assert low.local_cost == pytest.approx(0.3167, abs=5e-4)
    assert low.api_cost == pytest.approx(1.0333, abs=5e-4)
    assert high.target == "api"
    assert high.reason == REASON_API_CHEAPER
    assert high.local_cost == pytest.approx(1.1833, abs=5e-4)
    assert high.api_cost == pytest.approx(1.0333, abs=5e-4)


def test_equal_cost_starts_with_the_api_and_says_so() -> None:
    """The doc's tie rule: equal cost is not evidence for the local model."""
    flat = Forecast(
        api_reference_cost=1.0,
        api_cost_local_first=0.5,
        api_cost_api_first=0.5,
        latency_local_first=2.0,
        latency_api_first=2.0,
        price_version="price-2026-10",
    )
    choice = first_target(50, evidence=_Profile(1.0), forecast=flat, anchor_lower_bound=1.0)

    assert choice.target == "api"
    assert choice.reason == REASON_TIE_KEEPS_API
    assert choice.local_cost == choice.api_cost


def test_a_missing_price_version_takes_the_conservative_path() -> None:
    """§10.3: no reliable cost estimate means API first, and no invented dollar amount."""
    unpriced = Forecast(
        api_reference_cost=1.0,
        api_cost_local_first=0.20,
        api_cost_api_first=1.0,
        latency_local_first=10.0,
        latency_api_first=4.0,
        price_version=None,
    )
    choice = first_target(25, evidence=_agreed(), forecast=unpriced, anchor_lower_bound=0.90)

    assert (choice.target, choice.reason) == ("api", REASON_NO_PRICE_VERSION)
    assert choice.local_cost is None
    assert choice.api_cost is None


def test_a_reference_cost_that_is_not_positive_is_no_price_version() -> None:
    """``C_api_reference`` has to be positive and explainable: zero is refused, not divided by."""
    zeroed = Forecast(
        api_reference_cost=0.0,
        api_cost_local_first=0.20,
        api_cost_api_first=1.0,
        latency_local_first=10.0,
        latency_api_first=4.0,
        price_version="price-2026-10",
    )
    choice = first_target(25, evidence=_agreed(), forecast=zeroed, anchor_lower_bound=0.90)

    assert (choice.target, choice.reason) == ("api", REASON_NO_PRICE_VERSION)


def test_no_profile_takes_the_conservative_path() -> None:
    """Nothing measured about this engine means nothing to compare, whatever the forecast says."""
    choice = first_target(25, evidence=None, forecast=_DOC_FORECAST, anchor_lower_bound=0.90)

    assert (choice.target, choice.reason) == ("api", REASON_NO_SUFFICIENT_PROFILE)
    assert choice.local_cost is None


def test_a_named_precondition_is_reported_rather_than_paraphrased() -> None:
    """A refused comparison hands back the profile's own words for what is missing."""
    thin = EngineEvidence(key="managed:lmstudio:qwen", references=2, judged=2, equivalent=2)

    choice = first_target(25, evidence=thin, forecast=_DOC_FORECAST, anchor_lower_bound=0.90)

    assert choice.target == "api"
    assert choice.reason == REASON_NO_SUFFICIENT_PROFILE
    assert BLOCKER_TOO_FEW_REFERENCES in choice.blockers


def test_the_builds_own_cost_flag_does_not_hold_the_comparison_shut() -> None:
    """A profile says "no cost estimate" because nothing in it can price a call; the forecast can.

    This is the distinction that keeps the rule reachable: taking the profile's blocker list whole
    would make the comparison wait for a flag no forecast could ever satisfy, so the day pricing
    lands the dial would still not move.
    """
    evidence = _agreed()
    assert BLOCKER_NO_COST_ESTIMATE in evidence.blockers()

    choice = first_target(25, evidence=evidence, forecast=_DOC_FORECAST, anchor_lower_bound=0.90)

    assert choice.target == "local"
    assert BLOCKER_NO_COST_ESTIMATE not in choice.blockers


def test_a_missing_anchor_bound_takes_the_conservative_path() -> None:
    """``r_local`` needs the anchor bound; without one the risk index is unmeasurable."""
    choice = first_target(25, evidence=_agreed(), forecast=_DOC_FORECAST)

    assert (choice.target, choice.reason) == ("api", REASON_NO_ANCHOR_BOUND)
    assert choice.local_cost is None


@pytest.mark.parametrize("dial", [0, 100, -1, 101])
def test_the_ends_of_the_dial_are_not_this_decisions_business(dial: int) -> None:
    """Step 3 fixes 0 and 100; accepting them here would let two rules claim one position."""
    with pytest.raises(ValueError, match="middle of the dial"):
        dial_risk(dial)
    with pytest.raises(ValueError, match="middle of the dial"):
        first_target(dial, evidence=_agreed(), forecast=_DOC_FORECAST, anchor_lower_bound=0.90)


def test_raising_the_dial_can_only_shrink_the_local_first_set() -> None:
    """§10.3: with everything else fixed, a higher dial never adds a position that starts local."""
    starts = [
        dial
        for dial in range(1, 100)
        if first_target(
            dial, evidence=_agreed(), forecast=_DOC_FORECAST, anchor_lower_bound=0.90
        ).target
        == "local"
    ]

    assert starts, "the example has to start local somewhere, or the check proves nothing"
    assert starts == list(range(1, starts[-1] + 1))


def test_substitution_risk_takes_the_worse_of_the_two_bounds() -> None:
    """§10.2: an anchor failure may not be averaged away by a large agreement sample."""
    assert substitution_risk(0.95, 0.80) == pytest.approx(0.20)
    assert substitution_risk(0.80, 0.95) == pytest.approx(0.20)
    assert substitution_risk(1.0, 1.0) == 0.0
    with pytest.raises(ValueError, match="lower bound"):
        substitution_risk(1.2, 0.5)


def test_dial_risk_is_the_handoffs_ratio() -> None:
    """``lambda(s) = s / (100 - s)``, transcribed, including the middle position."""
    assert dial_risk(25) == pytest.approx(1 / 3)
    assert dial_risk(50) == pytest.approx(1.0)
    assert dial_risk(90) == pytest.approx(9.0)
