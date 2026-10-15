"""The ten built-in categories and their rendering for the model (spec §7.3)."""

from ppma.core.surface.categories import (
    BUILTIN_CATEGORIES,
    Category,
    by_name,
    render_categories,
)
from ppma.core.surface.entry import Tier

TEN = [
    ("fact", None),
    ("goal", Tier.PROFILE),
    ("preference", Tier.PROFILE),
    ("pattern", Tier.PROFILE),
    ("relation", Tier.PROFILE),
    ("commitment", Tier.SITUATION),
    ("episode", Tier.SITUATION),
    ("decision", Tier.SITUATION),
    ("procedure", Tier.PROFILE),
    ("concept", Tier.PROFILE),
]


def test_the_ten_names_and_tiers_in_spec_order() -> None:
    assert [(c.name, c.default_tier) for c in BUILTIN_CATEGORIES] == TEN
    assert all(
        c.namespace is None and c.threshold is None and not c.own_call for c in BUILTIN_CATEGORIES
    )


def test_descriptions_and_identity_hints_follow_the_spec_table() -> None:
    cats = by_name(BUILTIN_CATEGORIES)
    assert cats["fact"].description.startswith(
        "The current value of something in the user's world: a measurement, status, setting or "
        "attribute. It has one value now and can change. *Weight 78.4 kg; lives in Berlin.*"
    )
    assert cats["goal"].identity_hint == ("owner", "source", "goal_id")
    assert cats["episode"].identity_hint == ("source", "occurrence")
    assert cats["concept"].identity_hint == ("name",)
    assert all(c.identity_hint for c in BUILTIN_CATEGORIES)


def test_short_rendering_is_the_name_and_first_sentence() -> None:
    rendered = render_categories(BUILTIN_CATEGORIES, full=False)
    assert rendered[0] == {
        "name": "fact",
        "description": "The current value of something in the user's world: a measurement, "
        "status, setting or attribute.",
    }
    assert rendered[4] == {
        "name": "relation",
        "description": "A lasting link between the user and a person, place or thing, or "
        "between two of them.",
    }
    assert all(set(item) == {"name", "description"} for item in rendered)


def test_full_rendering_has_the_whole_description_tier_and_hints() -> None:
    rendered = render_categories(BUILTIN_CATEGORIES, full=True)
    fact, goal = rendered[0], rendered[1]
    assert fact["tier"] == "per entry"
    assert goal["tier"] == "profile"
    assert fact["description"] == BUILTIN_CATEGORIES[0].description
    assert goal["identity_hint"] == ["owner", "source", "goal_id"]
    assert "data_fields" not in goal
    assert "extraction_hints" not in goal


def test_a_plugin_category_renders_its_fields_and_hints() -> None:
    meal = Category(
        name="diet.meal",
        namespace="diet",
        description="A logged meal. With its kcal.",
        identity_hint=("meal_id",),
        default_tier=Tier.SITUATION,
        data_fields=("kcal", "items"),
        extraction_hints="Keep the kcal figure exactly.",
        threshold=0.3,
    )
    short, full = (render_categories([meal], full=flag)[0] for flag in (False, True))
    assert short == {"name": "diet.meal", "description": "A logged meal."}
    assert full == {
        "name": "diet.meal",
        "tier": "situation",
        "description": "A logged meal. With its kcal.",
        "identity_hint": ["meal_id"],
        "data_fields": ["kcal", "items"],
        "extraction_hints": "Keep the kcal figure exactly.",
    }
    assert by_name([*BUILTIN_CATEGORIES, meal])["diet.meal"] is meal
