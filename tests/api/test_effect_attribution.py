"""An app's event is what confirms or contradicts a mission's effect (#774, #1809).

The effect record names the item the command meant (its args' id-shaped values, and the ids the
app's receipt added). An app event naming that id is the app saying the item is there; a removal
report saying it is gone contradicts. Nothing within the window leaves it unconfirmed, which the
record states by its closed window rather than by a timer.
"""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core import effects
from ppma.core.effects import CONFIRMED, CONTRADICTED, UNCONFIRMED, Effect, verdict_at
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import system_helpers as v0

ADD_BLOCK = "notes.add_block"


def _mission(report: str) -> dict[str, Any]:
    return {
        "outcome": "completed",
        "report": report,
        "evidence": ["the page has no date"],
        "proposed": {"commands": [], "plan": None},
    }


def _dispatch(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        dispatch={
            "goal": "Check the plan for gaps",
            "context": "The user keeps a plan page.",
            "tools": [ADD_BLOCK],
            "about": v0.external_ids(request)[:1],
            "deadline": None,
        },
        review="A mission can review the plan.",
    )


def _effect(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        commands=[
            {
                "target": "notes",
                "type": ADD_BLOCK,
                "args": {"text": "deadline?"},
                "about": v0.external_ids(request)[:1],
                "reason": "the mission reported a gap",
            }
        ],
        review="The mission found a gap; add a placeholder.",
    )


async def _reported(app: Any) -> bool:
    return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))


async def _dispatch_id(app: Any) -> str:
    found = await v0.records(app, "dispatches/")
    return next(key.removeprefix("dispatches/") for key in found)


async def _issued_command(app: Any) -> Any:
    seen = await v0.stream_until(app, lambda m: m.type == ADD_BLOCK)
    return seen[-1]


async def _attribute(app: Any) -> tuple[Any, str]:
    """Run the mission through to its effect, and record the item the app made.

    The item's id reaches the effect with the outcome — a create names it nowhere else — so the
    app's own event is made only once the record holds it: an event naming an id the effect never
    named is evidence for nothing, and an event whose ``occurred_at`` predates the effect is not
    evidence for it either (#1821 F2). Both wait here so neither is a coincidence.
    """
    command = await _issued_command(app)
    await v0.post(app, v0.outcome(command, result={"id": "blk-1"}))

    async def names_the_item() -> dict[str, Any] | None:
        record = await _effect_record(app, command.id)
        return record if record is not None and "blk-1" in record["item_ids"] else None

    await v0.wait_for(names_the_item)
    confirmation = v0.event("notes.block_created", payload={"id": "blk-1", "title": "deadline?"})
    await v0.post(app, confirmation)
    return command, confirmation.id


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch, _effect],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )


def _install(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        plans=[
            {
                "op": "install",
                "plan_id": "p1",
                "about": v0.external_ids(request)[:1],
                "ends": None,
                "steps": [
                    {
                        "step_id": "s1",
                        "kind": "effect",
                        "at": (v0.utcnow() + timedelta(milliseconds=500)).isoformat(),
                        "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                    }
                ],
            }
        ],
        review="Keep the gap visible.",
    )


async def _effect_record(app: Any, command_id: str) -> dict[str, Any] | None:
    found = await v0.records(app, "surface/effects/")
    return found.get(f"surface/effects/{command_id}")


@pytest.mark.anyio
async def test_an_app_event_naming_the_created_item_confirms_the_effects_window(
    tmp_path: Path,
) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        dispatch_id = await _dispatch_id(app)
        command, confirmation_id = await _attribute(app)

        async def confirmed() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and record["verdict"] == CONFIRMED else None

        record = await v0.wait_for(confirmed)
        assert record["command_id"] == command.id
        assert record["target"] == "notes"
        assert record["type"] == ADD_BLOCK
        assert record["proposed_by"] == [dispatch_id]
        assert record["item_ids"] == ["blk-1"]
        assert [(item["event_id"], item["exists"]) for item in record["evidence"]] == [
            (confirmation_id, True)
        ]


@pytest.mark.anyio
async def test_the_apps_removal_contradicts_it_and_keeps_both_reports(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        command, confirmation_id = await _attribute(app)

        async def confirmed() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and record["verdict"] == CONFIRMED else None

        await v0.wait_for(confirmed)
        removed = v0.event("notes.block_removed", payload={"id": "blk-1", "title": "deadline?"})
        await v0.post(app, removed)

        async def contradicted() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and record["verdict"] == CONTRADICTED else None

        record = await v0.wait_for(contradicted)
        assert [(item["event_id"], item["exists"]) for item in record["evidence"]] == [
            (confirmation_id, True),
            (removed.id, False),
        ]


@pytest.mark.anyio
async def test_a_step_a_missions_plan_fires_is_an_effect_of_that_mission(tmp_path: Path) -> None:
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch, _install],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        dispatch_id = await _dispatch_id(app)

        async def installed() -> dict[str, Any] | None:
            return (await v0.records(app, "surface/plans/")).get("surface/plans/p1")

        await v0.wait_for(installed)
        command = await _issued_command(app)

        async def recorded() -> dict[str, Any] | None:
            return await _effect_record(app, command.id)

        record = await v0.wait_for(recorded)
        assert record["proposed_by"] == [dispatch_id]
        assert record["target"] == "notes"
        assert record["type"] == ADD_BLOCK
        assert record["item_ids"] == []

        await v0.post(app, v0.outcome(command, result={"id": "blk-2"}))

        async def answered() -> dict[str, Any] | None:
            found = await _effect_record(app, command.id)
            return found if found is not None and "blk-2" in found["item_ids"] else None

        assert (await v0.wait_for(answered))["item_ids"] == ["blk-2"]


@pytest.mark.anyio
async def test_an_event_after_the_window_leaves_the_effect_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(effects, "EFFECT_WINDOW", timedelta(seconds=-1))
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        command, _ = await _attribute(app)

        async def issued() -> dict[str, Any] | None:
            return await _effect_record(app, command.id)

        record = await v0.wait_for(issued)
        # The app did report the item, but too late to be evidence for this effect.
        assert record["verdict"] is None
        assert record["item_ids"] == ["blk-1"]
        assert record["evidence"] == []
        assert verdict_at(Effect.model_validate(record), v0.utcnow()) == UNCONFIRMED
