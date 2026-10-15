"""The recurring run is decided from a settled pattern, whatever share of history is in."""

from typing import Any

from ppma.hyper_agent.adapters.models.demo.actions import propose

# The persona's run starts (demo plan §4): Mon-Sat 07:00-07:08, never Sunday.
STARTS = [
    "09-01T07:07", "09-02T07:07", "09-03T07:07", "09-04T07:02", "09-05T07:02", "09-07T07:08",
    "09-08T07:01", "09-09T07:00", "09-10T07:05", "09-11T07:03", "09-12T07:08", "09-14T07:02",
    "09-15T07:00", "09-16T07:06", "09-17T07:08", "09-18T07:03", "09-19T07:04", "09-21T07:05",
]  # fmt: skip
PLAN = {
    "category": "goal",
    "claim": {
        "data": {
            "type": "workout.plan_set",
            "payload": {
                "sessions": [
                    {
                        "kind": "run",
                        "minutes": 50,
                        "weekdays": ["mon", "tue", "wed", "thu", "fri", "sat"],
                    }
                ]
            },
        }
    },
}


def plan_after(count: int) -> list[dict[str, Any]]:
    memory: list[dict[str, Any]] = [
        PLAN,
        {
            "category": "pattern",
            "claim": {"data": {"behaviour": "morning run", "hour": 7}},
            "replicas": [{}] * count,
        },
    ]
    memory += [
        {
            "category": "episode",
            "claim": {
                "data": {
                    "type": "workout.session_recorded",
                    "payload": {"kind": "run", "start": f"2026-{start}:00Z"},
                }
            },
        }
        for start in STARTS[:count]
    ]
    for index, item in enumerate(memory):
        item["item_id"] = str(index)
    context = {
        "clock": "2026-09-01T00:00:00+00:00",
        "memory": memory,
        "state_records": [],
        "hubs": [],
        "manifests": [{"app": "calendar"}],
    }
    return [command for command in propose(context)["commands"] if command["type"] != "ui.notify"]


def test_the_run_waits_for_two_plan_weeks_of_runs_then_is_the_same_for_every_prefix() -> None:
    assert plan_after(3) == []
    assert plan_after(11) == []
    decided = [plan_after(count) for count in range(12, len(STARTS) + 1)]
    assert all(commands == decided[0] for commands in decided)
    block = decided[0][0]["args"]
    assert block["start"] == "2026-09-01T07:00:00+00:00"
    assert block["end"] == "2026-09-01T08:00:00+00:00"
    assert block["reminders"] == ["2026-09-01T06:45:00+00:00"]
    assert block["rrule"] == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA"
