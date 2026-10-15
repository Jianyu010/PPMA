"""The lunch chain cites this week's over-target-meals pattern, never an older week's (PPMA#115)."""

from datetime import UTC, datetime
from typing import Any

from ppma.hyper_agent.adapters.models.demo.actions import week_meal_pattern

NOW = datetime(2026, 10, 14, 12, 40, tzinfo=UTC)  # a Wednesday; its week starts Mon 2026-10-12


def _pattern(item_id: str, monday: str) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "category": "pattern",
        "claim": {"data": {"behaviour": "over-target meals", "context": monday}},
    }


def test_the_current_weeks_pattern_is_the_source_even_after_an_older_one() -> None:
    items = [_pattern("last-week", "2026-10-05"), _pattern("this-week", "2026-10-12")]
    assert week_meal_pattern(items, NOW) == "this-week"


def test_no_source_when_only_an_older_week_has_the_pattern() -> None:
    assert week_meal_pattern([_pattern("last-week", "2026-10-05")], NOW) is None
