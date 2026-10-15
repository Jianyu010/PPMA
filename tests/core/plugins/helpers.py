"""Shared fixtures for plug-in tests: a suite's category, verb, usage and guide, fresh stores."""

import itertools
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ppma.core.commit import Committer
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Tier
from ppma.core.surface.verb_types import ArgSpec, Effect, Verb
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore

NOW = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
APP = "health"

MEAL = Category(
    name="health.meal",
    namespace=APP,
    description="A logged meal with its energy. *Lunch of 1200 kcal.* Not a target (`goal`).",
    identity_hint=("meal_id",),
    default_tier=Tier.SITUATION,
    data_fields=("kcal", "meal_id"),
    threshold=0.6,
)
MEAL_BODY: dict[str, Any] = MEAL.model_dump(mode="json")

LOG_MEAL = Verb(
    name="health.log_meal",
    namespace=APP,
    description="Admit a logged meal as a health.meal entry.",
    args=(
        ArgSpec(name="record", type="record", description="The meal record's index."),
        ArgSpec(name="confidence", type="number", description="0 to 1."),
        ArgSpec(name="until", type="time", required=False, description="When it stops mattering."),
    ),
    effects=(
        Effect(
            primitive="create_entry",
            args={
                "category": "health.meal",
                "text": "$record.text",
                "data": "$record.data",
                "confidence": "$confidence",
                "until": "$until",
            },
        ),
        Effect(
            primitive="add_evidence",
            args={"entry_id": "$new", "summary": "$record.text|$application.reason|logged"},
        ),
        Effect(primitive="set_until", args={"entry_id": "$new", "until": "$until"}, when="$until"),
    ),
)
LOG_MEAL_BODY: dict[str, Any] = LOG_MEAL.model_dump(mode="json")

USAGE_BODY: dict[str, Any] = {"text": "health: logs meals and workouts; ask it for energy gaps."}
GUIDE_BODY: dict[str, Any] = {"text": "On a third over-target meal in a week, plan recovery runs."}


def clock() -> datetime:
    return NOW


def ids() -> Callable[[], str]:
    counter = itertools.count()
    return lambda: f"01J{next(counter):023d}"


def fresh() -> tuple[Committer, InMemoryStateStore]:
    """A Committer on fresh in-memory stores (built inside the running loop)."""
    state = InMemoryStateStore(clock=clock)
    ledger = InMemoryEventLedger(clock=clock)
    return Committer(ledger, state, clock=clock, ids=ids()), state
