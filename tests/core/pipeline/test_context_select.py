"""Bounded, relevant context selection per model question (PPMA#112)."""

import json
from typing import Any

from ppma.core.pipeline.context_select import (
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
        assert chosen.note().endswith("chars truncated")


def test_selection_is_deterministic() -> None:
    context = large_context()
    first = select_context(context, "surface.action")
    second = select_context(context, "surface.action")
    assert first == second
    assert json.dumps(first.context) == json.dumps(second.context)


def test_focus_hub_and_its_items_survive_and_others_drop() -> None:
    context = large_context()
    context["hubs"] = [hub("h1", ["item-000"]), hub("h2", ["item-050"])]
    chosen = select_context(context, "surface.command")
    selected_ids = {entry["item_id"] for entry in chosen.context["memory"]}
    assert "item-000" in selected_ids
    hubs = {entry["hub_id"] for entry in chosen.context["hubs"]}
    assert hubs == {"h1"}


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
