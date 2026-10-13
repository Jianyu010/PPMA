"""The S2 take's largest model question is bounded by the selector (PPMA#112).

Plays the same take as ``test_demo_determinism`` and measures, for every action-phase model
question, the full compiled context against the selected one. The full context is what the
hand-written fallback receives; the selected size is what a real model would.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.epistemic._context_select import BUDGETS, select_context
from ppma.epistemic.pipeline import Pipeline
from tests.api.test_demo_determinism import take


@pytest.mark.anyio
async def test_the_largest_action_question_is_bounded_and_measured(tmp_path: Path) -> None:
    rows: list[dict[str, Any]] = []
    original = Pipeline._question

    def spy(self: Pipeline, context: dict[str, Any], task: str) -> Any:
        chosen = select_context(context, task)
        rows.append({"task": task, "full": len(json.dumps(context)), "selected": chosen.chars})
        return original(self, context, task)

    Pipeline._question = spy  # type: ignore[method-assign]
    try:
        await take(tmp_path / "one")
    finally:
        Pipeline._question = original  # type: ignore[method-assign]

    action = [row for row in rows if row["task"] == "surface.action"]
    assert action
    for task, budget in BUDGETS.items():
        task_rows = [row for row in rows if row["task"] == task]
        for row in task_rows:
            assert row["selected"] <= budget
    largest = max(action, key=lambda row: row["full"])
    # The selector meaningfully shrinks the largest question a real model would receive.
    assert largest["selected"] < largest["full"]
