"""Bounded, relevant context selection per model question (PPMA#112)."""

import json
from datetime import UTC, datetime, timedelta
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


def _replica(app: str, observed_at: str) -> dict[str, Any]:
    return {"event_id": f"{app}-{observed_at}", "source": {"app": app}, "observed_at": observed_at}


def _stamp(days_ago: int, hour: int = 6) -> str:
    base = datetime(2026, 10, 13, hour, tzinfo=UTC)
    return (base - timedelta(days=days_ago)).isoformat()


def _minimal_context(memory: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "memory": memory,
        "hubs": [],
        "state_records": [],
        "manifests": [],
        "trigger": {},
        "clock": _stamp(0),
        "guide": "",
    }


def test_a_bounded_question_trims_old_replicas() -> None:
    replicas = [
        {
            "replica_id": f"r-{index:02d}",
            "event_id": f"e-{index:02d}",
            "source": {"app": "diet"},
            "observed_at": f"2026-10-{index + 1:02d}T06:00:00+00:00",
        }
        for index in range(10)
    ]
    large = item("pattern-large", "pattern", note="habit")
    large["replicas"] = replicas
    small = item("pattern-small", "pattern", note="habit")
    small["replicas"] = [
        _replica("diet", "2026-10-01T06:00:00+00:00"),
        _replica("diet", "2026-10-02T06:00:00+00:00"),
    ]
    context = _minimal_context([large, small])

    chosen = select_context(context, "memory.interpret")

    sent = {entry["item_id"]: entry for entry in chosen.context["memory"]}
    trimmed = sent["pattern-large"]
    assert [replica["observed_at"] for replica in trimmed["replicas"]] == [
        "2026-10-10T06:00:00+00:00",
        "2026-10-09T06:00:00+00:00",
        "2026-10-08T06:00:00+00:00",
    ]
    assert trimmed["replica_count"] == 10
    assert trimmed["first_observed_at"] == "2026-10-01T06:00:00+00:00"
    # Three or fewer replicas: byte-identical, no summary fields.
    assert sent["pattern-small"] == small
    assert "replica_count" not in sent["pattern-small"]
    # Pure: the stored item and the input context are untouched.
    assert len(large["replicas"]) == 10
    assert "replica_count" not in large
    assert json.dumps(context["memory"]) == json.dumps([large, small])


def test_replica_trimming_breaks_ties_by_replica_id() -> None:
    entry = item("pattern", "pattern")
    entry["replicas"] = [
        {"replica_id": value, "source": {"app": "diet"}, "observed_at": "2026-10-10T06:00:00+00:00"}
        for value in ("c", "a", "b", "d")
    ]
    chosen = select_context(_minimal_context([entry]), "memory.interpret")
    assert [replica["replica_id"] for replica in chosen.context["memory"][0]["replicas"]] == [
        "a",
        "b",
        "c",
    ]


def test_full_context_keeps_every_replica() -> None:
    entry = item("pattern", "pattern")
    entry["replicas"] = [
        _replica("diet", f"2026-10-{day:02d}T06:00:00+00:00") for day in range(1, 11)
    ]
    chosen = full_context(_minimal_context([entry]), "memory.interpret")
    assert len(chosen.context["memory"][0]["replicas"]) == 10
    assert "replica_count" not in chosen.context["memory"][0]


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


def test_intake_context_keeps_this_weeks_over_target_meals() -> None:
    # Rehearsal case (PPMA#209): two pattern items, each carrying ~60 replicas, were attached to
    # hubs (priority 15), so they filled the 16 KB intake budget before the incoming meal's own
    # diet items (priority 17) and the day before's two over-target meals were dropped. The
    # pattern ids sort first so the untrimmed items win the budget under the old selector; see the
    # commit body — this test fails against the pre-PPMA#209 code (16 KB, no trimming).

    def attached(item_id: str, category: str, replicas: list[dict[str, Any]]) -> dict[str, Any]:
        entry = item(item_id, category, note="aim " * 100)
        entry["replicas"] = replicas
        return entry

    pattern_replicas = [_replica("diet", _stamp(60 - step, 7)) for step in range(60)]
    attached_items = [
        attached("00-pattern-0", "pattern", pattern_replicas),
        attached("00-pattern-1", "pattern", pattern_replicas),
        attached("zz-goal-0", "goal", [_replica("health", _stamp(20))]),
        attached("zz-goal-1", "goal", [_replica("health", _stamp(21))]),
        attached("zz-goal-2", "goal", [_replica("health", _stamp(22))]),
        attached("zz-mail", "episode", [_replica("mail", _stamp(3))]),
        attached("zz-pref", "preference", [_replica("health", _stamp(10))]),
        attached("zz-health", "episode", [_replica("health", _stamp(5))]),
    ]
    hubs = []
    for index, entry in enumerate(attached_items):
        hub_entry = hub(f"hub-{index}", [entry["item_id"]])
        hub_entry["summary"] = "hub " * 120
        hubs.append(hub_entry)

    diet_episodes = []
    for index in range(150):
        entry = item(f"diet-{index:03d}", "episode", note="meal " * 250)
        entry["claim"]["data"]["over_target"] = index < 2
        entry["replicas"] = [_replica("diet", _stamp(1 if index < 2 else 2 + index % 42, 8))]
        diet_episodes.append(entry)

    manifests = [
        {
            "app": app,
            "tools": [{"name": f"{app}.tool", "schema": "s" * (2500 if app == "diet" else 400)}],
        }
        for app in ("calendar", "diet", "health", "mail", "workout", "megaentrance")
    ]
    context = {
        "memory": attached_items + diet_episodes,
        "hubs": hubs,
        "state_records": [],
        "manifests": manifests,
        "trigger": {"kind": "event", "type": "diet.meal_logged", "event_id": "lunch"},
        "event": {"id": "lunch", "type": "diet.meal_logged", "source": {"app": "diet"}},
        "guide": "",
        "clock": _stamp(0, 12),
    }

    chosen = select_context(context, "memory.interpret")

    ids = {entry["item_id"] for entry in chosen.context["memory"]}
    assert {"diet-000", "diet-001"} <= ids
    assert chosen.chars <= BUDGETS["memory.interpret"]


def test_action_context_keeps_every_manifest_and_the_goals() -> None:
    # Real-model rehearsal (PPMA#213): at the old 24 KB budget a surface.action question filled with
    # state records (scheduler timers and a command) and only part of the manifests (priority 30),
    # so the identity items (priority 40) never fitted and the model saw no goal to weigh the action
    # against. See the commit body — this test fails against the pre-PPMA#213 code (24 KB).

    def item_chars(entry: dict[str, Any]) -> int:
        return len(json.dumps(entry, default=str))

    attached = item("over-target meals", "pattern", note="aim " * 380)
    attached["replicas"] = [_replica("diet", _stamp(2))]
    hubs = [hub("hub-00", [attached["item_id"]])]
    hubs[0]["summary"] = "hub " * 120
    for index in range(1, 11):
        entry = hub(f"hub-{index:02d}", [])
        entry["summary"] = "hub " * 120
        hubs.append(entry)
    assert all(500 <= item_chars(entry) <= 700 for entry in hubs)

    state_records = [record(f"timers/timer-{index:02d}", index, "t" * 400) for index in range(19)]
    state_records.append(record("commands/cmd-00", 19, "c" * 400))
    assert 8_000 <= sum(map(item_chars, state_records)) <= 9_400

    schema = {
        "calendar": 5_300,
        "health": 3_700,
        "diet": 2_400,
        "workout": 2_200,
        "mail": 1_800,
        "megaentrance": 20,
    }
    manifests = [
        {"app": app, "tools": [{"name": f"{app}.tool", "schema": "s" * size}]}
        for app, size in schema.items()
    ]
    assert 15_000 <= sum(map(item_chars, manifests)) <= 17_000

    identity = [item(f"goal-{index}", "goal", note="aim " * 400) for index in range(3)]
    for index in range(3):
        entry = item(f"pattern-{index}", "pattern", note="habit " * 300)
        entry["replicas"] = [_replica("diet", _stamp(30 - step, 7)) for step in range(10)]
        identity.append(entry)
    identity.append(item("preference-0", "preference", note="rule " * 400))
    assert all(1_500 <= item_chars(entry) <= 2_500 for entry in identity[:3] + identity[6:])

    episodes = [item(f"episode-{index:03d}", note="meal " * 100) for index in range(150)]

    context = {
        "memory": [attached, *identity, *episodes],
        "hubs": hubs,
        "state_records": state_records,
        "manifests": manifests,
        "trigger": {"kind": "surface_changed"},
        "diff": ["surface/hubs/hub-00"],
        "guide": "",
        "clock": _stamp(0, 12),
    }

    chosen = select_context(context, "surface.action")

    apps = {manifest["app"] for manifest in chosen.context["manifests"]}
    assert apps == set(schema), apps
    ids = {entry["item_id"] for entry in chosen.context["memory"]}
    assert {f"goal-{index}" for index in range(3)} <= ids
    # The pattern items are trimmed to their newest replicas and stay under 2,500 chars each.
    sent = {entry["item_id"]: entry for entry in chosen.context["memory"]}
    for index in range(3):
        entry = sent[f"pattern-{index}"]
        assert 1_500 <= item_chars(entry) <= 2_500, item_chars(entry)
        assert entry["replica_count"] == 10
    assert chosen.chars <= BUDGETS["surface.action"]


def _state(
    key: str, version: int, value: dict[str, Any] | None = None, filler: int = 0
) -> dict[str, Any]:
    payload = dict(value or {})
    if filler:
        payload["filler"] = "f" * filler
    return {"key": key, "value": payload, "version": version}


def test_action_context_tells_the_reviewed_hub_apart_from_the_state_ledger() -> None:
    # Real-model rehearsal (PPMA#222): in a long take the 67 state records (~37 KB) all ranked at
    # priority 20, so the manifests (30) and identity items (40) never fitted the 48 KB budget and
    # the model chose without the apps' tools or the user's aims. Now only the reviewed hub's
    # records and the still-open commands stay at 20; the rest fall behind identity items. See the
    # commit body — this test fails against the pre-PPMA#222 code (every state record at 20).

    def item_chars(entry: dict[str, Any]) -> int:
        return len(json.dumps(entry, default=str))

    hubs = [hub("hub-00", ["pattern-0"])]
    hubs[0]["summary"] = "hub " * 120
    for index in range(1, 11):
        entry = hub(f"hub-{index:02d}", [])
        entry["summary"] = "hub " * 120
        hubs.append(entry)

    state_records = [
        _state(
            f"scheduler/timers/timer-{index:02d}",
            index,
            {"payload": {"hub_id": "hub-00" if index == 0 else f"hub-{index % 10 + 1:02d}"}},
            440,
        )
        for index in range(27)
    ]
    for index in range(20):
        value: dict[str, Any] = {
            "hub_id": "hub-00" if index < 2 else f"hub-{index % 10 + 1:02d}",
            "outcome": "executed",
            "result": ["r" * 75 for _ in range(5)],
        }
        state_records.append(_state(f"commands/cmd-{index:02d}", 100 + index, value, 45))
    state_records += [
        _state(f"calibration/labels/{index:02d}", index, {"label": "calibrated"}, 440)
        for index in range(20)
    ]
    assert len(state_records) == 67
    assert 35_000 <= sum(map(item_chars, state_records)) <= 40_000

    schema = {
        "calendar": 5_300,
        "health": 3_700,
        "diet": 2_400,
        "workout": 2_200,
        "mail": 1_800,
        "megaentrance": 20,
    }
    manifests = []
    for app, size in schema.items():
        tool = "mail.send" if app == "mail" else f"{app}.tool"
        manifests.append({"app": app, "tools": [{"name": tool, "schema": "s" * size}]})
    assert 15_000 <= sum(map(item_chars, manifests)) <= 17_000

    identity = [item(f"goal-{index}", "goal", note="aim " * 80) for index in range(3)]
    identity += [item(f"relation-{index}", "relation", note="rel " * 80) for index in range(3)]
    identity += [item(f"pattern-{index}", "pattern", note="habit " * 80) for index in range(3)]
    episodes = [item(f"episode-{index:03d}", note="meal " * 100) for index in range(150)]

    context = {
        "memory": [*identity, *episodes],
        "hubs": hubs,
        "state_records": state_records,
        "manifests": manifests,
        "trigger": {"kind": "surface_changed"},
        "diff": ["surface/hubs/hub-00"],
        "guide": "",
        "clock": _stamp(0, 12),
    }

    chosen = select_context(context, "surface.action")

    apps = {manifest["app"] for manifest in chosen.context["manifests"]}
    assert apps == set(schema), apps
    keys = {entry["key"] for entry in chosen.context["state_records"]}
    assert {"scheduler/timers/timer-00", "commands/cmd-00", "commands/cmd-01"} <= keys
    ids = {entry["item_id"] for entry in chosen.context["memory"]}
    assert {f"relation-{index}" for index in range(3)} <= ids
    assert chosen.chars <= BUDGETS["surface.action"]


def test_an_open_command_of_another_hub_keeps_the_high_priority() -> None:
    # A ``commands/`` record with no ``outcome`` is still in flight, so it ranks with the focus
    # hubs' state (priority 20) even when its hub is not under review; a settled command of that
    # same hub falls to the background (PPMA#222).
    timers = [
        record(f"scheduler/timers/timer-{index:03d}", 1000 + index, "t" * 600)
        for index in range(60)
    ]
    open_command = record("commands/open", 5, "o" * 600)
    open_command["value"]["hub_id"] = "hub-other"
    settled = record("commands/settled", 1, "s" * 600)
    settled["value"]["hub_id"] = "hub-other"
    settled["value"]["outcome"] = "executed"
    context = {
        "memory": [],
        "hubs": [hub("hub-focus", [])],
        "state_records": [*timers, open_command, settled],
        "manifests": [],
        "trigger": {"kind": "surface_changed"},
        "diff": ["surface/hubs/hub-focus"],
        "guide": "",
        "clock": _stamp(0, 12),
    }

    chosen = select_context(context, "surface.command")

    keys = {entry["key"] for entry in chosen.context["state_records"]}
    assert "commands/open" in keys
    assert "commands/settled" not in keys
