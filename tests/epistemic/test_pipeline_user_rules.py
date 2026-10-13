"""PPMA#110: user corrections pin and user requests surface in the core, not the adapter.

The inference adapter here ignores user messages: it proposes an empty ``IntakePlan`` and an empty
``ActionPlan``. The two product guarantees the demo used to supply must still hold.
"""

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.epistemic.decisions import ActivationDecision, DecisionKind
from ppma.epistemic.pipeline import CORE_REQUEST_FALLBACK, Pipeline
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
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


async def _empty_stream() -> AsyncIterator[str]:
    for _ in ():
        yield ""


class IgnoringInference:
    """An inference adapter that ignores user messages: empty intake and action plans."""

    def _provenance(self) -> ModelProvenance:
        return ModelProvenance(adapter="ignoring", model="none", at=NOW)

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        del content, task
        return Extraction(
            value=schema.model_validate({}),
            confidence=None,
            calibrated=False,
            provenance=self._provenance(),
        )

    async def generate(self, request: GenerateRequest) -> Generation:
        del request
        return Generation(text="{}", usage=Usage(), provenance=self._provenance())

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        del request
        return _empty_stream()

    async def decide(self, request: DecideRequest) -> Decision:
        chosen = request.options[0]
        return Decision(
            value=chosen,
            probabilities={
                option: (0.9 if option == chosen else 0.1) for option in request.options
            },
            calibrated=True,
            provenance=self._provenance(),
        )


def message(type_: str, payload: dict[str, Any]) -> Message:
    return Message(
        id="01JZ0000000000000000000001",
        kind=Kind.EVENT,
        type=type_,
        space="demo",
        source=Source(app="megaentrance", app_version="0.1.0"),
        occurred_at=NOW,
        payload=payload,
    )


def pipeline(state: InMemoryStateStore) -> Pipeline:
    inference = IgnoringInference()
    return Pipeline(state, inference, inference, inference, clock=lambda: NOW)


def item_values(decision: ActivationDecision) -> list[Mapping[str, Any]]:
    return [
        delta.value
        for delta in decision.deltas
        if delta.key.startswith("memory/items/") and delta.value is not None
    ]


async def seed_request(state: InMemoryStateStore, event_id: str, app: str) -> None:
    """A committed request item, its hub, and the unreviewed surface change."""
    item = {
        "item_id": "item-1",
        "category": "episode",
        "claim": {"text": "Remind me", "data": {"event_id": event_id, "text": "Remind me"}},
    }
    hub = {"hub_id": "hub-1", "items": [{"item_id": "item-1"}], "open_command_ids": []}
    pending = {
        "entries": [
            {
                "cause_id": event_id,
                "cause": {"type": "user.request", "source_app": app, "event_id": event_id},
                "diff": ["surface/hubs/hub-1"],
            }
        ]
    }
    await state.commit(
        "demo",
        (
            StateChange(key="memory/items/item-1", value=item),
            StateChange(key="surface/hubs/hub-1", value=hub),
            StateChange(key="surface/pending", value=pending),
        ),
        PROVENANCE,
    )


@pytest.mark.anyio
async def test_intake_pins_a_user_correction_the_adapter_ignores() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    trigger = EventTrigger(
        "demo",
        1,
        message(
            "user.correction",
            {"text": "No nuts", "structured": {"rule": "no_nuts", "app": "diet"}},
        ),
    )
    decision = await pipeline(state).run(trigger, BACKGROUND)
    assert decision is not None
    assert decision.kind is DecisionKind.UPDATE_STATE
    items = item_values(decision)
    assert len(items) == 1
    item = items[0]
    assert item["pinned"] is True
    assert item["origin"] == "user"
    assert item["category"] == "preference"
    assert item["claim"]["text"] == "No nuts"


@pytest.mark.anyio
async def test_intake_surfaces_a_user_request_the_adapter_ignores() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    trigger = EventTrigger("demo", 1, message("user.request", {"text": "Remind me"}))
    decision = await pipeline(state).run(trigger, BACKGROUND)
    assert decision is not None
    hubs = [
        delta
        for delta in decision.deltas
        if delta.key.startswith("surface/hubs/") and delta.value is not None
    ]
    assert hubs
    pending = next(delta for delta in decision.deltas if delta.key == "surface/pending")
    assert pending.value is not None
    assert pending.value["entries"][0]["cause"]["type"] == "user.request"


@pytest.mark.anyio
async def test_action_proposes_a_scored_fallback_for_a_user_request() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    await seed_request(state, "req-1", "megaentrance")
    trigger = SurfaceChangedTrigger(
        "demo", ("surface/hubs/hub-1",), NOW, await state.version("demo"), ("req-1",)
    )
    decision = await pipeline(state).run(trigger, BACKGROUND)
    assert decision is not None
    # The acknowledgement is proposed separately; the Core adds it once it survives filtering.
    assert decision.commands == ()
    assert decision.kind is DecisionKind.UPDATE_STATE
    (fallback,) = decision.fallbacks
    event_id, app, command = fallback
    assert event_id == "req-1"
    assert app == "megaentrance"
    assert command.type == "ui.notify"
    assert command.target == "megaentrance"
    assert command.effect_key == "request:req-1"
    assert command.rationale == CORE_REQUEST_FALLBACK
    assert command.args["body"] == "Remind me"


@pytest.mark.anyio
async def test_action_never_acknowledges_the_same_request_twice() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    await seed_request(state, "req-1", "megaentrance")
    await state.commit(
        "demo",
        (
            StateChange(
                key="commands/command-1",
                value={
                    "effect_key": "request:req-1",
                    "type": "ui.notify",
                    "target": "megaentrance",
                },
            ),
        ),
        PROVENANCE,
    )
    trigger = SurfaceChangedTrigger(
        "demo", ("surface/hubs/hub-1",), NOW, await state.version("demo"), ("req-1",)
    )
    decision = await pipeline(state).run(trigger, BACKGROUND)
    assert decision is not None
    assert decision.kind is DecisionKind.UPDATE_STATE
    assert decision.commands == ()
