"""PPMA#215: an action review's commands stay bound to the hub it reviews."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.epistemic import records
from ppma.epistemic._pipeline_plans import ActionPlan, ToolCandidate
from ppma.epistemic.commit import Committer
from ppma.epistemic.gate import Gate
from ppma.epistemic.pipeline import Pipeline, _normalise_target
from ppma.epistemic.triggers import BACKGROUND, EventTrigger, SurfaceChangedTrigger
from ppma.gateway import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    Usage,
)
from ppma.memory.hub import Hub
from ppma.memory.types import Provenance
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


class StubGenerator:
    """Return a fixed action plan as generated JSON."""

    def __init__(self, plan: ActionPlan) -> None:
        self._plan = plan

    async def generate(self, request: GenerateRequest) -> Generation:
        return Generation(text=self._plan.model_dump_json(), usage=Usage(), provenance=PROVENANCE)

    async def stream(self, request: GenerateRequest) -> Any:
        yield self._plan.model_dump_json()


class StubExtractor:
    """Parse the action plan's JSON; any other schema (intake) is an empty plan."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        if task != "surface.action_plan":
            return Extraction(
                value=schema.model_validate({}),
                confidence=None,
                calibrated=False,
                provenance=PROVENANCE,
            )
        payload = json.loads(content)
        if isinstance(payload, dict) and "review" in payload:
            content = str(payload["review"])
        return Extraction(
            value=schema.model_validate_json(content),
            confidence=None,
            calibrated=False,
            provenance=PROVENANCE,
        )


class StubDecider:
    """Always issue, with a calibrated probability."""

    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value="issue",
            probabilities={option: 0.9 if option == "issue" else 0.1 for option in request.options},
            calibrated=True,
            provenance=PROVENANCE,
        )


def command(*, hub_id: str | None = None) -> ToolCandidate:
    return ToolCandidate(
        target="calendar",
        type="calendar.add_block",
        args={},
        rationale="serve the hub",
        hub_id=hub_id,
    )


def candidate(*, target: str, type_: str) -> ToolCandidate:
    return ToolCandidate(target=target, type=type_, args={}, rationale="serve the hub")


def hub_value(hub_id: str) -> dict[str, Any]:
    return Hub(
        hub_id=hub_id,
        summary=hub_id,
        i0=0.5,
        t0=NOW,
        provenance=Provenance(at=NOW, trigger="seed"),
    ).model_dump(mode="json")


async def state_with_hubs(*hub_ids: str) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        "demo",
        tuple(
            StateChange(key=f"surface/hubs/{hub_id}", value=hub_value(hub_id)) for hub_id in hub_ids
        ),
        COMMIT,
    )
    return state


async def state_with_calendar() -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        records.SYSTEM_SPACE,
        (
            StateChange(
                key=records.manifest_key("calendar"),
                value=AppManifest(
                    app="calendar", version="0.1.0", display_name="Calendar"
                ).model_dump(),
            ),
        ),
        COMMIT,
    )
    return state


async def state_with_calendar_tools(*names: str) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    tools = [
        ToolDecl(
            name=name,
            description="a tool",
            input_schema={},
            effect=ToolEffect.CREATE,
            reversible=True,
        )
        for name in names
    ]
    await state.commit(
        records.SYSTEM_SPACE,
        (
            StateChange(
                key=records.manifest_key("calendar"),
                value=AppManifest(
                    app="calendar", version="0.1.0", display_name="Calendar", tools=tools
                ).model_dump(),
            ),
        ),
        COMMIT,
    )
    return state


async def run_action(state: InMemoryStateStore, plan: ActionPlan, diff: tuple[str, ...]) -> Any:
    inference = StubExtractor()
    pipeline = Pipeline(state, inference, StubGenerator(plan), StubDecider(), clock=lambda: NOW)
    trigger = SurfaceChangedTrigger(
        space="demo", diff=diff, at=NOW, version=await state.version("demo")
    )
    decision = await pipeline.run(trigger, BACKGROUND)
    assert decision is not None
    return decision


async def commit(state: InMemoryStateStore, decision: Any) -> None:
    deadline = NOW + timedelta(days=1)
    decision = replace(
        decision,
        commands=tuple(
            replace(draft, expires_at=draft.expires_at or deadline) for draft in decision.commands
        ),
    )
    committer = Committer(InMemoryEventLedger(clock=lambda: NOW), state, clock=lambda: NOW)
    await committer.apply(
        "demo",
        decision,
        trigger="surface:0",
        confidences=tuple(0.9 for _ in decision.commands),
    )


async def command_ids(state: InMemoryStateStore) -> set[str]:
    return {
        record.key.removeprefix("commands/")
        for record in await state.list("demo", prefix="commands/")
    }


@pytest.mark.anyio
async def test_one_hub_binds_every_unbound_command_and_commit_links_them() -> None:
    state = await state_with_hubs("h1")
    decision = await run_action(
        state, ActionPlan(commands=[command(), command()]), ("surface/hubs/h1",)
    )
    assert [draft.hub_id for draft in decision.commands] == ["h1", "h1"]

    await commit(state, decision)
    record = await state.get("demo", "surface/hubs/h1")
    assert record is not None
    hub = Hub.model_validate(record.value)
    assert set(hub.open_command_ids) == await command_ids(state)
    assert len(hub.open_command_ids) == 2


@pytest.mark.anyio
async def test_a_command_that_names_its_own_hub_keeps_it() -> None:
    state = await state_with_hubs("h1", "h2")
    decision = await run_action(
        state, ActionPlan(commands=[command(hub_id="h2")]), ("surface/hubs/h1",)
    )
    assert decision.commands[0].hub_id == "h2"


@pytest.mark.anyio
async def test_several_hubs_leave_an_unbound_command_unbound_with_a_note() -> None:
    state = await state_with_hubs("h1", "h2")
    decision = await run_action(
        state,
        ActionPlan(commands=[command()], rationale="serve"),
        ("surface/hubs/h1", "surface/hubs/h2"),
    )
    assert decision.commands[0].hub_id is None
    assert "command calendar.add_block has no hub: 2 hubs under review" in decision.rationale


@pytest.mark.anyio
async def test_an_outcome_for_a_bound_command_resumes_its_hub() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command()])
    decision = await run_action(state, plan, ("surface/hubs/h1",))
    await commit(state, decision)
    (command_id,) = await command_ids(state)

    outcome = Message(
        id="01JZ0000000000000000000099",
        kind=Kind.EVENT,
        type="command.outcome",
        space="demo",
        source=Source(app="calendar", app_version="0.1.0"),
        occurred_at=NOW,
        causation_id=command_id,
        payload={"status": "executed", "path": "auto"},
    )
    intake_decision = await Pipeline(
        state, StubExtractor(), StubGenerator(plan), StubDecider(), clock=lambda: NOW
    ).run(EventTrigger("demo", 1, outcome), BACKGROUND)
    assert intake_decision is not None
    pending = next(
        delta for delta in intake_decision.deltas if delta.key == "surface/pending" and delta.value
    )
    assert any("surface/hubs/h1" in entry["diff"] for entry in (pending.value or {})["entries"])


@pytest.mark.anyio
async def test_a_target_equal_to_its_type_goes_to_that_app() -> None:
    state = await state_with_calendar()
    plan = ActionPlan(
        commands=[candidate(target="calendar.add_block", type_="calendar.add_block")],
        rationale="serve",
    )
    decision = await run_action(state, plan, ())
    assert [draft.target for draft in decision.commands] == ["calendar"]
    assert (
        "command calendar.add_block: normalised from target=calendar.add_block, "
        "type=calendar.add_block" in decision.rationale
    )


@pytest.mark.anyio
async def test_an_unknown_target_stays_and_the_gate_drops_it() -> None:
    state = await state_with_calendar()
    plan = ActionPlan(
        commands=[candidate(target="nonexistent", type_="calendar.add_block")], rationale="serve"
    )
    decision = await run_action(state, plan, ())
    assert [draft.target for draft in decision.commands] == ["nonexistent"]
    assert "normalised" not in decision.rationale
    assert await Gate(state).check_commands("demo", decision.commands) == [
        "no manifest for app 'nonexistent'"
    ]


@pytest.mark.anyio
async def test_a_type_whose_app_is_unknown_is_left_unchanged() -> None:
    state = await state_with_calendar()
    plan = ActionPlan(
        commands=[candidate(target="ghost.add_block", type_="ghost.add_block")], rationale="serve"
    )
    decision = await run_action(state, plan, ())
    assert [draft.target for draft in decision.commands] == ["ghost.add_block"]
    assert "normalised" not in decision.rationale
    assert await Gate(state).check_commands("demo", decision.commands) == [
        "no manifest for app 'ghost.add_block'"
    ]


@pytest.mark.anyio
async def test_an_unnamespaced_type_goes_to_its_target_apps_tool() -> None:
    state = await state_with_calendar_tools("calendar.add_block")
    plan = ActionPlan(commands=[candidate(target="calendar", type_="add_block")], rationale="serve")
    decision = await run_action(state, plan, ())
    assert [draft.type for draft in decision.commands] == ["calendar.add_block"]
    assert [draft.target for draft in decision.commands] == ["calendar"]
    assert (
        "command calendar.add_block: normalised from target=calendar, type=add_block"
        in decision.rationale
    )
    assert await Gate(state).check_commands("demo", decision.commands) == []


@pytest.mark.anyio
async def test_an_unnamespaced_type_the_app_does_not_declare_stays_and_the_gate_drops_it() -> None:
    state = await state_with_calendar_tools("calendar.add_block")
    plan = ActionPlan(
        commands=[candidate(target="calendar", type_="delete_block")], rationale="serve"
    )
    decision = await run_action(state, plan, ())
    assert [draft.type for draft in decision.commands] == ["delete_block"]
    assert "normalised" not in decision.rationale
    assert await Gate(state).check_commands("demo", decision.commands) == [
        "app 'calendar' does not declare tool 'delete_block'"
    ]


def test_a_tool_named_in_the_target_field_goes_to_its_apps_tool() -> None:
    declared = {"diet": {"diet.energy_balance"}}
    candidate, note = _normalise_target(
        ToolCandidate(target="diet.energy_balance", type="query", args={}, rationale="serve"),
        declared,
    )
    assert (candidate.target, candidate.type) == ("diet", "diet.energy_balance")
    assert note == (
        "command diet.energy_balance: normalised from target=diet.energy_balance, type=query"
    )


def test_an_unnamespaced_type_goes_to_its_declared_tool() -> None:
    declared = {"calendar": {"calendar.add_block"}}
    candidate, note = _normalise_target(
        ToolCandidate(target="calendar", type="add_block", args={}, rationale="serve"), declared
    )
    assert (candidate.target, candidate.type) == ("calendar", "calendar.add_block")
    assert note == "command calendar.add_block: normalised from target=calendar, type=add_block"


def test_an_unknown_command_is_left_for_the_gate() -> None:
    declared = {"calendar": {"calendar.add_block"}}
    candidate, note = _normalise_target(
        ToolCandidate(target="x", type="create", args={}, rationale="serve"), declared
    )
    assert (candidate.target, candidate.type) == ("x", "create")
    assert note is None
