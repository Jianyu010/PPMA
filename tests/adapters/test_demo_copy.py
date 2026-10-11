"""On-screen copy from the built-in demo inference is readable: no raw dicts, floats or ISO."""

from typing import Any

from ppma.adapters.models._demo_intake import interpret

DASH, TIMES = chr(0x2013), chr(0xD7)


def goal_text(app: str, type_: str, payload: dict[str, Any]) -> str:
    plan = interpret(
        {
            "event": {
                "source": {"app": app},
                "type": type_,
                "occurred_at": "2026-09-01T00:00:00Z",
                "id": "e1",
                "payload": payload,
            },
            "memory": [],
            "hubs": [],
        }
    )
    return str(plan["operations"][0]["observation"]["claim"]["text"])


def test_goal_memory_reads_like_the_plan() -> None:
    assert (
        goal_text(
            "health",
            "health.goal_set",
            {"goal_id": "g", "measure": "weight_kg", "target": 70.0, "by": "2026-12-31"},
        )
        == "70 kg by Dec 31"
    )
    assert (
        goal_text("diet", "diet.target_set", {"target_id": "t", "kcal_per_day": 1900.0})
        == "1,900 kcal/day"
    )
    sessions = [
        {"kind": "run", "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat"], "minutes": 50},
        {"kind": "strength", "per_week": 2},
    ]
    assert (
        goal_text("workout", "workout.plan_set", {"plan_id": "p", "sessions": sessions})
        == f"run Mon{DASH}Sat, strength 2{TIMES}/week"
    )
