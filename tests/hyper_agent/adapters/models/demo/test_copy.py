"""On-screen copy from the built-in demo inference is readable: no raw dicts, floats or ISO."""

from typing import Any

from ppma.hyper_agent.adapters.models.demo.intake import interpret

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


def episode(type_: str, at: str, payload: dict[str, Any], cause: str | None = None) -> Any:
    return {
        "item_id": type_ + at + str(cause),
        "category": "episode",
        "claim": {
            "data": {
                "type": type_,
                "occurred_at": at,
                "payload": payload,
                "event_id": "e" + at + str(cause),
                "causation_id": cause,
            }
        },
        "replicas": [{}],
    }


def test_the_lunch_notice_names_the_third_meal_and_the_apps_numbers() -> None:
    from ppma.hyper_agent.adapters.models.demo.actions import propose

    week = "2026-10-12"
    results = {
        "energy:" + week: {"intake": 4760.0, "target": 3800.0, "gap": 960.0},
        "duration:" + week: {"minutes": 73.5},
        "projection:" + week: {"eta": "2027-05-27", "on_track": False},
        "slots:" + week: {
            "slots": [
                {"start": f"2026-10-{day}T17:00:00+00:00", "end": f"2026-10-{day}T22:00:00+00:00"}
                for day in (13, 14, 15)
            ]
        },
    }
    memory = [
        episode("diet.meal_logged", at, {"meal": meal, "over_target": True})
        for at, meal in [
            ("2026-10-12T12:30:00+00:00", "lunch"),
            ("2026-10-12T19:30:00+00:00", "dinner"),
            ("2026-10-13T12:40:00+00:00", "lunch"),
        ]
    ]
    memory.append(
        episode(
            "health.goal_set", "2026-09-01T00:00:00+00:00", {"target": 70.0, "by": "2026-12-31"}
        )
    )
    memory += [
        episode(
            "command.outcome", "2026-10-13T12:40:00+00:00", {"status": "executed", "result": r}, k
        )
        for k, r in results.items()
    ]
    issued = [
        {"command_id": key, "effect_key": key, "type": type_}
        for key, type_ in zip(
            results,
            [
                "diet.energy_balance",
                "workout.estimate_duration",
                "health.project_weight",
                "calendar.find_free_slots",
            ],
            strict=True,
        )
    ]
    plan = propose(
        {
            "clock": "2026-10-13T12:40:00+00:00",
            "memory": memory,
            "hubs": [],
            "state_records": [{"key": "commands/" + c["command_id"], "value": c} for c in issued],
            "manifests": [
                {"app": app} for app in ("calendar", "megaentrance", "workout", "health")
            ],
        }
    )
    notice = next(c for c in plan["commands"] if c["type"] == "ui.notify")["args"]
    assert notice["title"] == "This week is drifting"
    assert notice["severity"] == "info"
    assert notice["body"] == (
        "Today's lunch is your 3rd over-budget meal; you're ~960 kcal behind, "
        "about 74 min of running. I pencilled in 3 evening runs."
    )
