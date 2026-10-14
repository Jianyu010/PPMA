"""PPMA#87: goals the apps report show as the apps' records, not as weak inferences.

An app-held goal (``diet.target_set``, ``health.goal_set``, ``workout.plan_set``) is the app's own
authoritative record: the private demo ledger carries ``app`` origin and the source's authority,
not an observation count. The public v0.2.0 memory view remains ``user|inferred``.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma_contracts.memory import MemoryView, StatementOrigin
from tests.api import helpers
from tests.api.test_demo import AUTH, DEMO, _ledger, running_demo
from tests.api.test_demo_scenarios import event, register, send

WEIGHT = "70 kg by Dec 31"
KCAL = "1,900 kcal/day"
PLAN = "run Mon\u2013Sat, strength 2\u00d7/week"


async def _about_me(app: Any) -> MemoryView:
    response = await helpers.request(
        app, "GET", f"/v0/spaces/{DEMO}/memory/views/about_me", headers=AUTH
    )
    assert response.status == 200, response.body
    return MemoryView.model_validate(response.json())


@pytest.mark.anyio
async def test_reported_goals_carry_the_app_origin_and_authority_confidence(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        await send(
            app,
            event(
                "health",
                "health.goal_set",
                "2026-10-12T06:00:00Z",
                {"goal_id": "g-weight", "measure": "weight_kg", "target": 70.0, "by": "2026-12-31"},
            ),
        )
        await send(
            app,
            event(
                "diet",
                "diet.target_set",
                "2026-10-12T06:00:01Z",
                {"target_id": "t-kcal", "kcal_per_day": 1900},
            ),
        )
        await send(
            app,
            event(
                "workout",
                "workout.plan_set",
                "2026-10-12T06:00:02Z",
                {
                    "plan_id": "p-run",
                    "sessions": [
                        {"kind": "run", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat"]},
                        {"kind": "strength", "per_week": 2},
                    ],
                },
            ),
        )

        view = await _about_me(app)
        goals = {statement.text: statement for statement in view.statements}
        for text in (WEIGHT, KCAL, PLAN):
            assert text in goals, [s.text for s in view.statements]
            assert goals[text].origin is StatementOrigin.INFERRED
            assert goals[text].confidence == 1.0

        entries = (await _ledger(app, limit=10000))["entries"]
        ledger_goals = {
            entry["text"]: entry
            for entry in entries
            if entry["kind"] == "memory" and entry.get("origin") == "app"
        }
        for text in (WEIGHT, KCAL, PLAN):
            assert ledger_goals[text]["confidence"] == 1.0


@pytest.mark.anyio
async def test_inferred_pattern_keeps_its_count_based_confidence(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        for hour in [12, 19]:
            await send(
                app,
                event(
                    "diet",
                    "diet.meal_logged",
                    f"2026-10-12T{hour}:00:00Z",
                    {"over_target": True, "kcal_est": 1100},
                ),
            )
        await send(
            app,
            event(
                "diet",
                "diet.meal_logged",
                "2026-10-13T12:40:00Z",
                {"over_target": True, "kcal_est": 1650},
            ),
        )

        view = await _about_me(app)
        pattern = next(
            s
            for s in view.statements
            if s.text == "Repeated app-reported over-target meals this week"
        )
        assert pattern.origin is StatementOrigin.INFERRED
        assert pattern.confidence == pytest.approx(2 / 3)
