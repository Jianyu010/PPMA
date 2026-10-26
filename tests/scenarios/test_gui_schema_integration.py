"""The canonical #1285 scenario validator rejects malformed GUI steps (#1293)."""

from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from tests.scenarios.schema import Case


def _case() -> dict[str, object]:
    return {
        "id": "web-request-box",
        "title": "GUI submits a synthetic request",
        "tier": "weekly",
        "status": "probation",
        "implementation": "documented",
        "differs_by": "route",
        "platforms": ["linux"],
        "backends": ["any"],
        "budget": {"calls": 1, "minutes": 1},
        "setup": {"profile": "fake"},
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Ask"}}],
        "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
    }


def test_gui_step_is_validated_by_the_real_reservoir() -> None:
    case = Case.model_validate(_case())
    assert case.steps[0]["gui"]["action"] == "click"


@pytest.mark.parametrize(
    "step",
    [
        {"action": "click", "selector": "#ask", "name": "Ask"},
        {"action": "click", "role": "button", "name": ""},
        {"action": "fill", "role": "button", "name": "Ask", "value": "hello"},
        {"action": "click", "role": "button", "name": {"en": "Ask"}},
    ],
)
def test_gui_step_cannot_bypass_schema(step: dict[str, object]) -> None:
    data = deepcopy(_case())
    data["steps"] = [{"gui": step}]
    with pytest.raises(ValidationError, match="invalid gui step"):
        Case.model_validate(data)
