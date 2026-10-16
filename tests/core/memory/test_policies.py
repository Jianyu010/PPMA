"""Support estimation, promotion evidence and TTL helpers (ADR-0016 §5)."""

from datetime import timedelta

from ppma.core.memory import Claim, MemoryItem
from ppma.core.memory.categories import CategorySpec, PromotionPolicy
from ppma.core.memory.policies import BetaSupportEstimator, due_for_deactivation
from ppma.core.memory.types import Origin, Tier
from tests.core.memory.helpers import T0, prov


def test_beta_support_matches_the_adr_example() -> None:
    estimator = BetaSupportEstimator()
    assert estimator.confidence(supports=34, contrary=2) == 35 / 38  # ≈ 0.921


def test_beta_support_with_no_evidence_is_the_prior_mean() -> None:
    assert BetaSupportEstimator().confidence(supports=0, contrary=0) == 0.5


def test_beta_support_moves_with_contrary_evidence() -> None:
    estimator = BetaSupportEstimator()
    base = estimator.confidence(supports=3, contrary=0)
    assert estimator.confidence(supports=3, contrary=1) < base


def test_promotion_policy_qualifies_on_replicas_days_and_confidence() -> None:
    policy = PromotionPolicy(min_replicas=3, min_distinct_days=2, min_confidence=0.6)
    assert policy.qualifies(replicas=3, distinct_days=2, confidence=0.61)
    assert not policy.qualifies(replicas=2, distinct_days=2, confidence=0.9)
    assert not policy.qualifies(replicas=3, distinct_days=1, confidence=0.9)
    assert not policy.qualifies(replicas=3, distinct_days=2, confidence=0.5)


def _item(last_reinforced: object) -> MemoryItem:
    return MemoryItem(
        item_id="i1",
        category="fact",
        identity_key="k",
        identity={"subject": "user"},
        claim=Claim(text="x", data={"subject": "user"}),
        confidence=0.8,
        tier=Tier.STM,
        origin=Origin.APP_FACT,
        created_at=last_reinforced,
        last_reinforced_at=last_reinforced,
        provenance=prov(),
    )


def test_due_for_deactivation_only_past_ttl() -> None:
    spec = CategorySpec(name="fact", identity_fields=("subject",), ttl=timedelta(days=1))
    fresh = _item(T0)
    stale = _item(T0 - timedelta(days=2))
    assert not due_for_deactivation(fresh, spec, T0)
    assert due_for_deactivation(stale, spec, T0)


def test_no_ttl_never_deactivates() -> None:
    spec = CategorySpec(name="fact", identity_fields=("subject",))
    assert not due_for_deactivation(_item(T0 - timedelta(days=999)), spec, T0)
