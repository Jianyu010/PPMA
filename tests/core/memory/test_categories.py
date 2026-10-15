"""Category socket: the ten generic nouns, identity, authority and statistics (ADR-0017)."""

import pytest

from ppma.core.memory import Claim
from ppma.core.memory.categories import (
    DEFAULT_REGISTRY,
    Authority,
    CategorySpec,
    PromotionPolicy,
)
from ppma.core.memory.operations import UnknownCategoryError
from ppma.core.memory.policies import BetaSupportEstimator
from ppma.core.memory.types import Origin

TEN = {
    "fact",
    "goal",
    "preference",
    "pattern",
    "relation",
    "commitment",
    "episode",
    "decision",
    "procedure",
    "concept",
}


def test_default_registry_has_exactly_the_adr_nouns() -> None:
    assert set(DEFAULT_REGISTRY.specs) == TEN


@pytest.mark.parametrize(
    ("category", "data"),
    [
        ("fact", {"subject": "user", "predicate": "weight", "scope": "global"}),
        ("goal", {"owner": "user", "source": "health", "goal_id": "g1"}),
        ("preference", {"person": "user", "dimension": "runs", "context": "time"}),
        ("pattern", {"subject": "user", "behaviour": "run", "context": "morning"}),
        ("relation", {"subject": "user", "relation": "plays_tennis_with", "object": "Alex"}),
        ("commitment", {"owner": "user", "obligation_id": "o1"}),
        ("episode", {"source": "diet", "occurrence_id": "m1"}),
        ("decision", {"owner": "user", "decision_id": "d1"}),
        ("procedure", {"trigger": "diet.meal_logged", "action": "consider", "scope": "suite"}),
        ("concept", {"concept_id": "endurance"}),
    ],
)
def test_identity_key_is_stable_and_category_scoped(category: str, data: dict[str, str]) -> None:
    spec = DEFAULT_REGISTRY.get(category)
    key = spec.identity_key(Claim(text="x", data=data))
    assert key
    assert spec.identity_key(Claim(text="different wording", data=data)) == key


def test_identity_missing_field_fails_loudly() -> None:
    spec = DEFAULT_REGISTRY.get("fact")
    with pytest.raises(KeyError):
        spec.identity_key(Claim(text="x", data={"subject": "user"}))


def test_unknown_category_is_an_error() -> None:
    with pytest.raises(UnknownCategoryError):
        DEFAULT_REGISTRY.get("mood")


def test_goal_is_authority_bound_and_promotes_immediately() -> None:
    goal = DEFAULT_REGISTRY.get("goal")
    assert goal.authority.identity_source_field == "source"
    assert goal.promotion.authority_promotes
    assert goal.pinnable


def test_procedure_is_never_pinnable() -> None:
    assert not DEFAULT_REGISTRY.get("procedure").pinnable


def test_pattern_is_always_statistical() -> None:
    pattern = DEFAULT_REGISTRY.get("pattern")
    assert all(pattern.is_statistical(origin) for origin in Origin)


def test_preference_is_statistical_only_when_not_a_user_assertion() -> None:
    preference = DEFAULT_REGISTRY.get("preference")
    assert preference.is_statistical(Origin.INFERRED)
    assert preference.is_statistical(Origin.APP_FACT)
    assert not preference.is_statistical(Origin.USER)


def test_a_custom_spec_can_be_registered_without_touching_the_defaults() -> None:
    spec = CategorySpec(
        name="mood",
        identity_fields=("person",),
        authority=Authority(identity_source_field="source"),
        promotion=PromotionPolicy(min_replicas=1),
    )
    assert spec.identity_key(Claim(text="x", data={"person": "user"})) == '{"person":"user"}'
    assert BetaSupportEstimator().confidence(supports=1, contrary=0) > 0.5


def test_identity_components_containing_separators_never_collide() -> None:
    spec = DEFAULT_REGISTRY.get("fact")
    one = {"subject": "a|predicate=b", "predicate": "c", "scope": "s"}
    two = {"subject": "a", "predicate": "b|predicate=c", "scope": "s"}
    assert spec.identity_key(Claim(text="x", data=one)) != spec.identity_key(
        Claim(text="x", data=two)
    )


def test_identity_key_is_canonical_json_of_the_parts() -> None:
    spec = DEFAULT_REGISTRY.get("fact")
    data = {"subject": "user", "predicate": "weight", "scope": "global"}
    key = spec.identity_key(Claim(text="x", data=data))
    assert key == '{"predicate":"weight","scope":"global","subject":"user"}'
