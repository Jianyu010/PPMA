"""The pipeline bounds and records the context sent to a model (PPMA#112)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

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
        value = schema.model_validate_json(content) if task == "surface.action_plan" else schema()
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
async def test_command_question_reserves_room_for_the_candidate() -> None:
    state = await state_with_records(200)
    capture = LargeCommandInference()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    trigger = SurfaceChangedTrigger("demo", ("surface/hubs/h1",), NOW, 5)
    decision = await pipe.run(trigger, BACKGROUND)
    assert decision is not None
    assert capture.decide_states
    for sent in capture.decide_states:
        assert len(sent) <= BUDGETS["surface.command"]
    command_contexts = [
        ref
        for ref in decision.basis
        if ref.kind == "context" and ref.ref.startswith("surface.command:")
    ]
    assert command_contexts
    recorded = int(command_contexts[-1].ref.split("items/")[1].split(" ")[0])
    assert recorded == len(capture.decide_states[0])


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
    first = pipe._question(context, "surface.command")
    second = pipe._question(context, "surface.command")
    assert first.chars <= BUDGETS["surface.command"]
    assert json.dumps(first.context) == json.dumps(second.context)


@pytest.mark.anyio
async def test_action_extraction_receives_the_registered_tool_schema() -> None:
    class ReviewCapture(StubInference):
        async def extract[T: BaseModel](
            self, content: str, schema: type[T], *, task: str
        ) -> Extraction[T]:
            self.extract_content = content
            return Extraction(
                value=schema.model_validate({"rationale": "no effect"}),
                confidence=None,
                calibrated=False,
                provenance=_prov(),
            )

    state = InMemoryStateStore(clock=lambda: NOW)
    manifest = {
        "app": "notes",
        "tools": [
            {
                "name": "notes.move",
                "input_schema": {
                    "type": "object",
                    "required": ["destination"],
                    "properties": {"destination": {"type": "string"}},
                    "additionalProperties": False,
                },
            }
        ],
    }
    await state.commit("_ppma", (StateChange(key="apps/notes", value=manifest),), PROVENANCE)
    capture = ReviewCapture()
    pipe = Pipeline(state, capture, capture, capture, clock=lambda: NOW)
    await pipe.run(SurfaceChangedTrigger("demo", (), NOW, 1), BACKGROUND)
    payload = json.loads(capture.extract_content)
    assert payload["manifests"] == [manifest]
    assert json.loads(payload["review"])["rationale"] == "stub"
    assert payload["clock"] == NOW.isoformat()
    notice = next(tool for tool in payload["standard_commands"] if tool["name"] == "ui.notify")
    assert "body" in notice["input_schema"].get("properties", {})
