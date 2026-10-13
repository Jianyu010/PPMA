"""Bounded, relevant context selection per model question (PPMA#112)."""

import json
from typing import Any

from ppma.epistemic._context_select import (
    BUDGETS,
    GUIDE_CHARS,
    Selected,
    full_context,
    select_context,
)


def item(
    item_id: str,
    category: str = "episode",
    *,
    event_id: str | None = None,
    occurred_at: str = "2026-10-13T06:00:00+00:00",
    note: str = "",
) -> dict[str, Any]:
    data: dict[str, Any] = {"type": "x", "occurred_at": occurred_at}
    if event_id is not None:
        data["event_id"] = event_id
    return {
        "item_id": item_id,
        "category": category,
        "claim": {"text": note or item_id, "data": data},
        "replicas": [],
        "confidence": 0.8,
        "tier": "ltm",
        "lifecycle": "active",
        "pinned": False,
        "created_at": occurred_at,
    }


def hub(hub_id: str, item_ids: list[str]) -> dict[str, Any]:
    return {"hub_id": hub_id, "items": [{"item_id": value} for value in item_ids]}


def record(key: str, version: int, filler: str = "") -> dict[str, Any]:
    return {"key": key, "value": {"filler": filler or key}, "version": version}


def large_context(count: int = 200) -> dict[str, Any]:
    memory = [
        item(
            f"item-{index:03d}",
            note="x" * 400,
            occurred_at=f"2026-10-{(index % 13) + 1:02d}T06:00:00+00:00",
        )
        for index in range(count)
    ]
    records = [record(f"commands/cmd-{index:03d}", index, "y" * 200) for index in range(100)]
    return {
        "memory": memory,
        "hubs": [hub("h1", ["item-000", "item-001"])],
        "state_records": records,
        "manifests": [{"app": "calendar", "tools": [{"name": "calendar.add_block"}]}],
        "trigger": {"kind": "event", "type": "diet.meal_logged", "event_id": "e1"},
        "event": {"id": "e1", "type": "diet.meal_logged", "payload": {"over_target": True}},
        "diff": ["surface/hubs/h1"],
        "guide": "Guide " * 4000,
        "clock": "2026-10-13T06:00:00+00:00",
    }


def test_budget_is_enforced_per_task() -> None:
    context = large_context()
    for task, budget in BUDGETS.items():
        chosen = select_context(context, task)
        assert isinstance(chosen, Selected)
        assert chosen.chars <= budget, task
        assert chosen.truncated
        assert " chars truncated; surface " in chosen.note()


def test_selection_is_deterministic() -> None:
    context = large_context()
    first = select_context(context, "surface.action")
    second = select_context(context, "surface.action")
    assert first == second
    assert json.dumps(first.context) == json.dumps(second.context)


def test_every_hub_and_its_items_are_sent_for_every_task() -> None:
    # The whole surface goes into every question; no hub is matched away (PPMA#197).
    context = large_context()
    context["hubs"] = [hub("h1", ["item-000"]), hub("h2", ["item-050"])]
    for task in ("memory.interpret", "surface.action", "surface.command"):
        chosen = select_context(context, task)
        assert {entry["hub_id"] for entry in chosen.context["hubs"]} == {"h1", "h2"}, task
        ids = [entry["item_id"] for entry in chosen.context["memory"]]
        assert ids[:2] == ["item-000", "item-050"], task
        assert (chosen.surface_hubs, chosen.surface_items) == (2, 2)


def test_the_surface_is_sent_whole_outside_the_budget() -> None:
    # A surface larger than the task budget is still sent whole; the budget bounds only the rest.
    context = large_context()
    surface = [f"item-{index:03d}" for index in range(100)]
    context["hubs"] = [hub(f"h{index:03d}", [item_id]) for index, item_id in enumerate(surface)]
    chosen = select_context(context, "memory.interpret")
    ids = {entry["item_id"] for entry in chosen.context["memory"]}
    assert set(surface) <= ids
    assert len(chosen.context["hubs"]) == 100
    assert chosen.surface_chars > BUDGETS["memory.interpret"]
    assert chosen.chars <= BUDGETS["memory.interpret"]
    assert chosen.note().endswith(f"surface 100 hubs/100 items/{chosen.surface_chars} chars")


def test_state_records_keep_the_newest_first() -> None:
    context = large_context()
    chosen = select_context(context, "surface.command")
    keys = [record["key"] for record in chosen.context["state_records"]]
    assert keys
    assert "commands/cmd-099" in keys
    assert "commands/cmd-000" not in keys


def test_fixed_fields_are_always_kept() -> None:
    context = large_context()
    chosen = select_context(context, "surface.action").context
    assert chosen["trigger"] == context["trigger"]
    assert chosen["clock"] == context["clock"]
    assert chosen["diff"] == context["diff"]


def test_identity_items_outrank_old_facts() -> None:
    memory = [item("old", occurred_at="2020-01-01T00:00:00+00:00")]
    for index in range(300):
        memory.append(item(f"f-{index:03d}", note="z" * 300))
    memory.append(item("goal-1", "goal", note="aim", occurred_at="2026-10-13T06:00:00+00:00"))
    context = {
        "memory": memory,
        "hubs": [],
        "state_records": [],
        "manifests": [],
        "trigger": {},
        "clock": "2026-10-13T06:00:00+00:00",
        "guide": "",
    }
    chosen = select_context(context, "memory.interpret")
    categories = {entry["item_id"]: entry["category"] for entry in chosen.context["memory"]}
    assert "goal-1" in categories


def test_full_context_keeps_everything() -> None:
    context = large_context()
    chosen = full_context(context, "surface.action")
    assert chosen.full
    assert chosen.context is context
    assert chosen.items == len(context["memory"])
    assert chosen.note().endswith("full")


def test_oversized_fixed_fields_are_bounded_without_losing_identity() -> None:
    context = large_context()
    context["event"] = {
        "id": "e-big",
        "type": "mail.received",
        "payload": {"subject": "hi", "body": "mail " * 10_000},
    }
    chosen = select_context(context, "memory.interpret")
    assert chosen.chars <= BUDGETS["memory.interpret"]
    assert chosen.truncated
    event = chosen.context["event"]
    assert event["id"] == "e-big"
    assert event["type"] == "mail.received"
    assert "[truncated" in event["payload"]["body"]


def test_bounding_fixed_fields_does_not_mutate_the_input() -> None:
    context = large_context()
    context["event"] = {
        "id": "e-big",
        "type": "mail.received",
        "payload": {"body": "mail " * 10_000},
    }
    before = json.dumps(context["event"])
    select_context(context, "memory.interpret")
    assert json.dumps(context["event"]) == before


def test_the_guide_is_sent_whole_outside_the_budget() -> None:
    # The guide is the model's playbook (ADR-0022 §3): a large memory never squeezes it out, and
    # memory selection is the same as without a guide (PPMA#191).
    guide = "\n".join(f"### {n}. Procedure {n}\n" + "step " * 300 for n in range(1, 15))
    with_guide = {**large_context(400), "guide": guide}
    without_guide = {**large_context(400), "guide": ""}

    chosen = select_context(with_guide, "memory.interpret")
    plain = select_context(without_guide, "memory.interpret")

    assert chosen.context["guide"] == guide[:GUIDE_CHARS]
    assert "### 14. Procedure 14" in chosen.context["guide"]
    assert chosen.context["memory"] == plain.context["memory"]
    assert chosen.chars == plain.chars <= BUDGETS["memory.interpret"]


def _replica(app: str, observed_at: str) -> dict[str, Any]:
    return {"event_id": f"{app}-{observed_at}", "source": {"app": app}, "observed_at": observed_at}


def test_the_lunch_question_sees_mondays_over_target_meals() -> None:
    # Rehearsal 3 (PPMA#197): six apps' manifests filled the intake budget, so the model saw 4
    # memory items and could not count this week's over-target meals. Memory about the incoming
    # event's app now ranks first, and only that app's manifest is sent for intake.
    unrelated = []
    for index in range(300):
        entry = item(f"health-{index:03d}", note="v" * 300, occurred_at="2026-10-13T05:00:00+00:00")
        entry["replicas"] = [_replica("health", "2026-10-13T05:00:00+00:00")]
        unrelated.append(entry)
    meals = []
    for index, at in enumerate(
        ["2026-10-12T08:05:00+00:00", "2026-10-12T12:45:00+00:00", "2026-10-12T19:30:00+00:00"]
    ):
        entry = item(f"meal-{index}", note="meal", occurred_at="2026-09-01T00:00:00+00:00")
        entry["claim"]["data"]["source"] = "diet"
        entry["replicas"] = [_replica("diet", at)]
        meals.append(entry)
    manifests = [
        {"app": app, "tools": [{"name": f"{app}.tool", "schema": "s" * 3000}]}
        for app in ("calendar", "diet", "health", "mail", "workout", "megaentrance")
    ]
    context = {
        "memory": unrelated + meals,
        "hubs": [],
        "state_records": [],
        "manifests": manifests,
        "trigger": {"kind": "event", "type": "diet.meal_logged", "event_id": "lunch"},
        "event": {"id": "lunch", "type": "diet.meal_logged", "source": {"app": "diet"}},
        "guide": "",
        "clock": "2026-10-13T12:40:00+00:00",
    }

    chosen = select_context(context, "memory.interpret")

    ids = [entry["item_id"] for entry in chosen.context["memory"]]
    assert {"meal-0", "meal-1", "meal-2"} <= set(ids)
    assert [manifest["app"] for manifest in chosen.context["manifests"]] == ["diet"]
    assert chosen.chars <= BUDGETS["memory.interpret"]
    # Other tasks still see every manifest they can fit (they choose tools).
    action = select_context(context, "surface.action")
    assert len(action.context["manifests"]) > 1
