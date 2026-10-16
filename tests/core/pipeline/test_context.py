"""The pipeline bounds and records the context sent to a model (PPMA#112)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.core import records
from ppma.core.pipeline import Pipeline
from ppma.core.pipeline.context_select import BUDGETS
from ppma.core.triggers import BACKGROUND, EventTrigger, SurfaceChangedTrigger
from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    Usage,
)
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


def _prov() -> ModelProvenance:
    return ModelProvenance(adapter="stub", model="stub", at=NOW)


class StubInference:
    """Capturing extractor/generator/decider returning minimal valid proposals."""

    def __init__(self) -> None:
        self.extract_content = ""
        self.generate_content = ""
        self.decide_states: list[str] = []

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        self.extract_content = content
        if task == "surface.action_plan":
            plan = json.loads(content).get("review", content)
            value = schema.model_validate_json(plan)
        else:
            value = schema()
        return Extraction(value=value, confidence=None, calibrated=False, provenance=_prov())

    async def generate(self, request: GenerateRequest) -> Generation:
        self.generate_content = request.messages[-1].content
        text = json.dumps({"commands": [], "rationale": "stub"})
        return Generation(text=text, usage=Usage(), provenance=_prov())

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        async def chunks() -> AsyncIterator[str]:
            yield ""

        return chunks()

    async def decide(self, request: DecideRequest) -> Decision:
        self.decide_states.append(request.state)
        share = 1.0 / len(request.options)
        return Decision(
            value=request.options[0],
            probabilities={option: share for option in request.options},
            calibrated=True,
            provenance=_prov(),
        )


def message() -> Message:
    return Message(
        id="01JZ0000000000000000000001",
        kind=Kind.EVENT,
        type="user.request",
        space="demo",
        source=Source(app="megaentrance", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"text": "track this"},
    )


async def state_with_records(count: int) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    changes = tuple(
        StateChange(key=f"commands/cmd-{index:03d}", value={"filler": "x" * 400})
        for index in range(count)
    )
    await state.commit("demo", changes, PROVENANCE)
    return state


async def state_with_diet_manifest() -> InMemoryStateStore:
    """A space whose system manifest declares one diet tool, for the allowed-commands list."""
    state = InMemoryStateStore(clock=lambda: NOW)
    tool = ToolDecl(
        name="diet.energy_balance",
        description="Log energy balance",
        input_schema={},
        effect=ToolEffect.CREATE,
        reversible=True,
    )
    manifest = AppManifest(app="diet", version="0.1.0", display_name="Diet", tools=(tool,))
    await state.commit(
        records.SYSTEM_SPACE,
        (StateChange(key=records.manifest_key("diet"), value=manifest.model_dump()),),
        PROVENANCE,
    )
    return state


@pytest.mark.anyio
async def test_intake_sends_a_bounded_context_and_records_it() -> None:
    state = await state_with_records(200)
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    decision = await pipe.run(EventTrigger("demo", 1, message()), BACKGROUND)
    assert decision is not None
    assert len(capture.extract_content) <= BUDGETS["memory.interpret"]
    assert json.loads(capture.extract_content).get("event") is not None
    contexts = [ref for ref in decision.basis if ref.kind == "context"]
    assert contexts
    assert contexts[0].ref.startswith("memory.interpret:")
    assert "full" not in contexts[0].ref


@pytest.mark.anyio
async def test_action_sends_a_bounded_context_and_records_it() -> None:
    state = await state_with_records(200)
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    assert len(capture.generate_content) <= BUDGETS["surface.action"]
    assert json.loads(capture.generate_content)["diff"] == ["surface/hubs/h1"]
    contexts = [ref for ref in decision.basis if ref.kind == "context"]
    assert contexts
    assert contexts[0].ref.startswith("surface.action:")
    assert "full" not in contexts[0].ref


@pytest.mark.anyio
async def test_action_question_carries_the_standard_commands() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    context = json.loads(capture.generate_content)
    types = {entry["type"] for entry in context["standard_commands"]}
    assert {"ui.notify", "ui.ask"} <= types
    assert len(capture.generate_content) <= BUDGETS["surface.action"]


@pytest.mark.anyio
async def test_bounded_action_plan_sends_the_review_and_allowed_commands() -> None:
    state = await state_with_diet_manifest()
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    payload = json.loads(capture.extract_content)
    assert payload["review"] == json.dumps({"commands": [], "rationale": "stub"})
    allowed = payload["allowed_commands"]
    assert {"target": "diet", "type": "diet.energy_balance"} in allowed
    assert {"target": "<the app the suite guide names>", "type": "ui.notify"} in allowed
    assert allowed == sorted(allowed, key=lambda entry: (entry["target"], entry["type"]))


@pytest.mark.anyio
async def test_unbounded_action_plan_sends_the_raw_review() -> None:
    state = await state_with_diet_manifest()
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW, bounded_context=False)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    assert capture.extract_content == json.dumps({"commands": [], "rationale": "stub"})


class LargeCommandInference(StubInference):
    """A generator proposing one command with an oversized args payload (PPMA#143)."""

    async def generate(self, request: GenerateRequest) -> Generation:
        self.generate_content = request.messages[-1].content
        text = json.dumps(
            {
                "commands": [
                    {
                        "target": "mail",
                        "type": "mail.send",
                        "args": {"body": "x" * 12_000},
                        "rationale": "send the tracked report",
                    }
                ],
                "rationale": "stub",
            }
        )
        return Generation(text=text, usage=Usage(), provenance=_prov())


@pytest.mark.anyio
async def test_command_state_is_the_action_context_plus_candidate() -> None:
    """PPMA#234: a command is scored against the review's own selected context."""
    state = await state_with_records(200)
    capture = LargeCommandInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    assert capture.decide_states
    action_context = json.loads(capture.generate_content)
    sent = json.loads(capture.decide_states[0])
    candidate = sent.pop("candidate")
    assert sent == action_context
    assert candidate["type"] == "mail.send"
    assert candidate["hub_id"] == "h1"
    command_contexts = [
        ref
        for ref in decision.basis
        if ref.kind == "context" and ref.ref.startswith("surface.action:")
    ]
    # The action question's own note, then one size note per scored candidate.
    assert len(command_contexts) == 2
    recorded = int(command_contexts[-1].ref.split("items/")[1].split(" ")[0])
    assert recorded == len(capture.decide_states[0])


@pytest.mark.anyio
async def test_unbounded_command_state_is_unchanged() -> None:
    """PPMA#234: the fixture/full-context path sends the same DecideRequest bytes as before."""
    state = InMemoryStateStore(clock=lambda: NOW)
    capture = LargeCommandInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW, bounded_context=False)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    await pipe.run(trigger, BACKGROUND)
    assert capture.decide_states == [
        '{"memory": [], "hubs": [], "state_records": [], "manifests": [], '
        '"trigger": {"kind": "surface"}, "guide": "", '
        '"clock": "2026-10-13T06:00:00+00:00", "diff": ["surface/hubs/h1"], '
        '"candidate": {"target": "mail", "type": "mail.send", '
        '"args": {"body": "' + "x" * 12_000 + '"}, "rationale": "send the tracked report", '
        '"expires_at": null, "hub_id": "h1", "effect_key": null, "sources": []}}'
    ]


@pytest.mark.anyio
async def test_full_context_mode_sends_everything() -> None:
    state = await state_with_records(200)
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW, bounded_context=False)
    decision = await pipe.run(EventTrigger("demo", 1, message()), BACKGROUND)
    assert decision is not None
    assert len(capture.extract_content) > BUDGETS["memory.interpret"]
    contexts = [ref for ref in decision.basis if ref.kind == "context"]
    assert contexts
    assert contexts[0].ref.endswith("full")


def _context_with_many_records() -> dict[str, Any]:
    return {
        "memory": [],
        "hubs": [],
        "state_records": [
            {"key": f"commands/c{index}", "value": {"x": "y" * 400}, "version": index}
            for index in range(200)
        ],
        "manifests": [],
        "trigger": {"kind": "surface"},
        "guide": "",
        "clock": NOW.isoformat(),
    }


def test_question_helper_bounds_and_is_deterministic() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    capture = StubInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    context = _context_with_many_records()
    first = pipe._question(context, "surface.action")
    second = pipe._question(context, "surface.action")
    assert first.chars <= BUDGETS["surface.action"]
    assert json.dumps(first.context) == json.dumps(second.context)
