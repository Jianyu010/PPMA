"""PPMA#110: user corrections pin and user requests surface in the core, not the adapter.

The inference adapter here ignores user messages: it proposes an empty ``IntakePlan`` and an empty
``ActionPlan``. The two product guarantees the demo used to supply must still hold.
"""

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.epistemic._pipeline_plans import IntakePlan
from ppma.epistemic.calibration import FixedCalibrator
from ppma.epistemic.commit import Committer
from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.decisions import ActivationDecision, DecisionKind
from ppma.epistemic.deliberation import Deliberation
from ppma.epistemic.gate import Gate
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
from ppma.memory.categories import DEFAULT_REGISTRY
from ppma.memory.hub import Hub, HubItem
from ppma.memory.item import Claim, MemoryItem
from ppma.memory.observation import Observation
from ppma.memory.operations import Observe
from ppma.memory.types import Origin, Provenance, SourceRef, Tier
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.manifest import AppManifest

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


class ReinforcingInference(IgnoringInference):
    """An adapter that, for a user request, only reinforces an existing item it already knows."""

    def __init__(self, claim: Claim) -> None:
        self._claim = claim

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        if task != "memory.interpret":
            return await super().extract(content, schema, task=task)
        plan = IntakePlan(
            operations=[
                Observe(
                    observation=Observation(
                        category="preference",
                        claim=self._claim,
                        source=SourceRef(app="megaentrance", event_id="seed", kind="event"),
                        observed_at=NOW,
                    ),
                    provenance=Provenance(at=NOW, trigger="seed"),
                )
            ]
        )
        return Extraction(
            value=schema.model_validate(plan.model_dump()),
            confidence=None,
            calibrated=False,
            provenance=self._provenance(),
        )


class PinningInference(IgnoringInference):
    """Pins every user correction as a new preference, as the built-in demo intake does."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        if task != "memory.interpret":
            return await super().extract(content, schema, task=task)
        plan = IntakePlan(
            operations=[
                Observe(
                    observation=Observation(
                        category="preference",
                        claim=Claim(
                            text="evening",
                            data={"person": "user", "dimension": "evening", "context": "x"},
                        ),
                        source=SourceRef(app="megaentrance", event_id="e", kind="user"),
                        observed_at=NOW,
                        origin=Origin.USER,
                        assertion=True,
                    ),
                    provenance=Provenance(at=NOW, trigger="e"),
                )
            ]
        )
        return Extraction(
            value=schema.model_validate(plan.model_dump()),
            confidence=None,
            calibrated=False,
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


def _pinned_item(item_id: str, claim: Claim) -> MemoryItem:
    spec = DEFAULT_REGISTRY.get("preference")
    return MemoryItem(
        item_id=item_id,
        category="preference",
        identity_key=spec.identity_key(claim),
        identity=spec.identity_parts(claim),
        claim=claim,
        confidence=1.0,
        tier=Tier.LTM,
        pinned=True,
        origin=Origin.USER,
        created_at=NOW,
        last_reinforced_at=NOW,
        provenance=Provenance(at=NOW, trigger="seed"),
    )


@pytest.mark.anyio
async def test_intake_corrects_the_statement_a_user_correction_names() -> None:
    """A correction with a statement id supersedes that claim instead of adding a second pin."""
    state = InMemoryStateStore(clock=lambda: NOW)
    claim = Claim(
        text="morning",
        data={"person": "user", "dimension": "wake", "context": "time", "value": "morning"},
    )
    item = _pinned_item("statement-1", claim)
    await state.commit(
        "demo",
        (StateChange(key=f"memory/items/{item.item_id}", value=item.model_dump(mode="json")),),
        PROVENANCE,
    )
    trigger = EventTrigger(
        "demo",
        1,
        message("user.correction", {"text": "evening", "statement_id": "statement-1"}),
    )

    decision = await pipeline(state).run(trigger, BACKGROUND)

    assert decision is not None
    items = item_values(decision)
    active_pinned = [value for value in items if value["pinned"] and value["lifecycle"] == "active"]
    assert len(active_pinned) == 1
    assert active_pinned[0]["claim"]["text"] == "evening"
    old = next(value for value in items if value["item_id"] == "statement-1")
    assert old["lifecycle"] == "superseded"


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


def _seeded_item(claim: Claim) -> MemoryItem:
    spec = DEFAULT_REGISTRY.get("preference")
    return MemoryItem(
        item_id="pref-1",
        category="preference",
        identity_key=spec.identity_key(claim),
        identity=spec.identity_parts(claim),
        claim=claim,
        confidence=0.5,
        tier=Tier.STM,
        origin=Origin.APP_FACT,
        created_at=NOW,
        last_reinforced_at=NOW,
        provenance=Provenance(at=NOW, trigger="seed"),
    )


async def _seed_attached_preference(state: InMemoryStateStore, claim: Claim) -> None:
    item = _seeded_item(claim)
    hub = Hub(
        hub_id="hub-1",
        summary=claim.text,
        items=(HubItem(item_id=item.item_id, identity_key=item.identity_key),),
        i0=0.5,
        t0=NOW,
        provenance=Provenance(at=NOW, trigger="seed"),
    )
    await state.commit(
        "demo",
        (
            StateChange(key=f"memory/items/{item.item_id}", value=item.model_dump(mode="json")),
            StateChange(key="surface/hubs/hub-1", value=hub.model_dump(mode="json")),
        ),
        PROVENANCE,
    )


@pytest.mark.anyio
async def test_intake_surfaces_a_request_that_only_reinforces_an_existing_item() -> None:
    """A request must move the surface even when the adapter only reinforces an attached item."""
    state = InMemoryStateStore(clock=lambda: NOW)
    claim = Claim(
        text="Prefers mornings",
        data={"person": "user", "dimension": "wake", "context": "time", "value": "morning"},
    )
    await _seed_attached_preference(state, claim)
    inference = ReinforcingInference(claim)
    pipeline_ = Pipeline(state, inference, inference, inference, clock=lambda: NOW)
    trigger = EventTrigger("demo", 1, message("user.request", {"text": "Remind me"}))

    decision = await pipeline_.run(trigger, BACKGROUND)

    assert decision is not None
    hubs = [
        delta
        for delta in decision.deltas
        if delta.key.startswith("surface/hubs/") and delta.value is not None
    ]
    assert hubs
    pending = next(delta for delta in decision.deltas if delta.key == "surface/pending")
    assert pending.value is not None
    assert any(entry["cause"]["type"] == "user.request" for entry in pending.value["entries"])


@pytest.mark.anyio
async def test_a_request_that_only_reinforces_an_item_is_still_acknowledged() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    claim = Claim(
        text="Prefers mornings",
        data={"person": "user", "dimension": "wake", "context": "time", "value": "morning"},
    )
    await _seed_attached_preference(state, claim)
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    gate = Gate(state)
    inference = ReinforcingInference(claim)
    pipeline_ = Pipeline(state, inference, inference, inference, clock=lambda: NOW)
    deliberation = Deliberation(inference, state, gate, pipeline=pipeline_)
    core = EpistemicCore(deliberation, gate, FixedCalibrator(), committer, clock=lambda: NOW)
    await core.register_manifest(
        AppManifest(app="megaentrance", version="0.1.0", display_name="Mega")
    )
    request = message("user.request", {"text": "Remind me"})
    await core.handle(EventTrigger("demo", 1, request), BACKGROUND)

    handled = await core.handle(
        SurfaceChangedTrigger("demo", (), NOW, await state.version("demo"), (request.id,)),
        BACKGROUND,
    )

    assert [command.message.type for command in handled.applied.commands] == ["ui.notify"]
    assert handled.applied.commands[0].message.target == "megaentrance"
    commands = await state.list("demo", prefix="commands/")
    assert any(record.value.get("effect_key") == f"request:{request.id}" for record in commands)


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


@pytest.mark.anyio
async def test_a_named_correction_supersedes_even_when_the_adapter_pins_one() -> None:
    # Review P1 on #141: the built-in demo pins every correction itself; a statement_id must still
    # supersede the named item, without a second active pin.
    state = InMemoryStateStore(clock=lambda: NOW)
    claim = Claim(
        text="morning",
        data={"person": "user", "dimension": "wake", "context": "time", "value": "morning"},
    )
    item = _pinned_item("statement-1", claim)
    await state.commit(
        "demo",
        (StateChange(key=f"memory/items/{item.item_id}", value=item.model_dump(mode="json")),),
        PROVENANCE,
    )
    trigger = EventTrigger(
        "demo", 1, message("user.correction", {"text": "evening", "statement_id": "statement-1"})
    )
    inference = PinningInference()
    decision = await Pipeline(state, inference, inference, inference, clock=lambda: NOW).run(
        trigger, BACKGROUND
    )

    assert decision is not None
    items = item_values(decision)
    active_pinned = [value for value in items if value["pinned"] and value["lifecycle"] == "active"]
    assert len(active_pinned) == 1
    assert active_pinned[0]["claim"]["text"] == "evening"
    old = next(value for value in items if value["item_id"] == "statement-1")
    assert old["lifecycle"] == "superseded"
    # Review P2: the corrected item keeps the target's identity (person, dimension, context).
    assert active_pinned[0]["identity_key"] == old["identity_key"]
