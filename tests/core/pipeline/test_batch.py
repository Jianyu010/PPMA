"""Batch intake and batch action over committed state (PPMA#168)."""

import json
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import BaseModel, ValidationError

from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.memory.categories import DEFAULT_REGISTRY
from ppma.core.memory.item import Claim, MemoryItem
from ppma.core.memory.operations import Observe
from ppma.core.memory.types import Origin, Tier
from ppma.core.memory.types import Provenance as MemoryProvenance
from ppma.core.pipeline import Pipeline
from ppma.core.pipeline.pending import PENDING_KEY
from ppma.core.pipeline.plans import ActionPlan, BatchIntakePlan, IntakePlan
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
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW, request_id="req-1")
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


def message(number: int) -> Message:
    return Message(
        id=f"01JZ{number:022d}",
        kind=Kind.EVENT,
        type="notes.page_saved",
        space="demo",
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"n": number},
    )


def _observe_plan(event_id: str) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "operations": [
            {
                "op": "observe",
                "provenance": {"at": NOW.isoformat()},
                "observation": {
                    "category": "episode",
                    "claim": {
                        "text": f"page {event_id}",
                        "data": {
                            "source": "notes",
                            "occurrence_id": event_id,
                            "event_id": event_id,
                        },
                    },
                    "source": {"app": "notes", "event_id": event_id},
                    "observed_at": NOW.isoformat(),
                    "origin": "app_fact",
                },
            }
        ],
        "rationale": f"plan {event_id}",
    }


class Stub:
    """An extractor/generator/decider that answers a whole batch in one call."""

    def __init__(self) -> None:
        self.extracts = 0
        self.generates = 0
        self.sent: dict[str, Any] | None = None
        self.plan: dict[str, Any] = {}
        self.only_first = False

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        payload = json.loads(content)
        if issubclass(schema, BatchIntakePlan):
            self.extracts += 1
            self.sent = payload
            events = payload["events"][:1] if self.only_first else payload["events"]
            plans = [_observe_plan(event["id"]) for event in events]
            value: BaseModel = BatchIntakePlan.model_validate({"plans": plans})
        elif schema is IntakePlan:
            value = IntakePlan.model_validate(self.plan)
        elif schema is ActionPlan:
            value = ActionPlan.model_validate_json(content)
        else:
            value = schema.model_validate({})
        return Extraction(
            value=cast(T, value), confidence=None, calibrated=False, provenance=PROVENANCE
        )

    async def generate(self, request: GenerateRequest) -> Generation:
        self.generates += 1
        return Generation(
            text=json.dumps({"commands": [], "rationale": "reviewed the batch"}),
            usage=Usage(),
            provenance=PROVENANCE,
        )

    async def stream(self, request: GenerateRequest) -> Any:
        yield ""

    async def decide(self, request: DecideRequest) -> Decision:
        share = 1.0 / len(request.options)
        return Decision(
            value=request.options[0],
            probabilities={option: share for option in request.options},
            calibrated=True,
            provenance=PROVENANCE,
        )


def pipeline(state: InMemoryStateStore, stub: Stub) -> Pipeline:
    return Pipeline(state, stub, stub, stub, clock=lambda: NOW)


def _operation_event_ids(decision: ActivationDecision) -> list[str]:
    delta = next(delta for delta in decision.deltas if delta.key.startswith("memory/operations/"))
    value = delta.value or {}
    return [
        operation["observation"]["source"]["event_id"]
        for operation in value["operations"]
        if "observation" in operation
    ]


@pytest.mark.anyio
async def test_a_batch_intake_makes_one_call_with_per_event_decisions() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    stub = Stub()
    pipe = pipeline(state, stub)
    messages = [message(1), message(2), message(3)]
    batch = tuple(messages)

    decisions = []
    for index, trigger_message in enumerate(messages):
        decision = await pipe.run(
            EventTrigger("demo", index + 1, trigger_message, batch=batch), BACKGROUND
        )
        assert decision is not None
        decisions.append(decision)

    assert stub.extracts == 1  # one shared memory.interpret call for the whole batch
    contexts = [next(ref.ref for ref in d.basis if ref.kind == "context") for d in decisions]
    assert len(set(contexts)) == 1  # all members must cite the actual shared model question
    assert stub.sent is not None
    assert {event["id"] for event in stub.sent["events"]} == {m.id for m in messages}
    assert stub.sent["event"]["id"] == messages[0].id  # this trigger's event is still "event"
    assert stub.sent["categories"]  # the category vocabulary is part of the question
    for index, (trigger_message, decision) in enumerate(zip(messages, decisions, strict=True)):
        batch_refs = [ref.ref for ref in decision.basis if ref.kind == "batch"]
        assert batch_refs == [f"{batch[0].id}:{index}/3"]
        assert _operation_event_ids(decision) == [trigger_message.id]  # per-event provenance


@pytest.mark.anyio
async def test_a_partial_batch_answer_is_not_reasked_for_each_member() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    stub = Stub()
    stub.only_first = True
    pipe = pipeline(state, stub)
    messages = [message(1), message(2), message(3)]
    batch = tuple(messages)

    decisions = []
    for index, trigger_message in enumerate(messages):
        decision = await pipe.run(
            EventTrigger("demo", index + 1, trigger_message, batch=batch), BACKGROUND
        )
        assert decision is not None
        decisions.append(decision)

    assert stub.extracts == 1  # an absent plan is an empty plan, never a new call
    assert decisions[0].rationale == f"plan {messages[0].id}"
    assert _operation_event_ids(decisions[0]) == [messages[0].id]
    for decision in decisions[1:]:
        assert decision.rationale == "no plan for this event in its batch"
        assert decision.kind is DecisionKind.UPDATE_STATE
        assert _operation_event_ids(decision) == []


@pytest.mark.anyio
async def test_unknown_category_and_unknown_item_are_dropped_with_a_reason() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    stub = Stub()
    stub.plan = {
        "operations": [
            {
                "op": "observe",
                "provenance": {"at": NOW.isoformat()},
                "observation": {
                    "category": "calendar.event",
                    "claim": {"text": "unknown category", "data": {"event_id": "e"}},
                    "source": {"app": "calendar", "event_id": "e"},
                    "observed_at": NOW.isoformat(),
                    "origin": "app_fact",
                },
            },
            {
                "op": "resolve",
                "item_id": "ghost",
                "reason": "model hallucinated a target",
                "provenance": {"at": NOW.isoformat()},
            },
            {
                "op": "observe",
                "provenance": {"at": NOW.isoformat()},
                "observation": {
                    "category": "episode",
                    "claim": {
                        "text": "kept",
                        "data": {"source": "notes", "occurrence_id": "e"},
                    },
                    "source": {"app": "notes", "event_id": "e"},
                    "observed_at": NOW.isoformat(),
                    "origin": "app_fact",
                },
            },
        ],
        "rationale": "model proposals",
    }

    decision = await pipeline(state, stub).run(EventTrigger("demo", 1, message(1)), BACKGROUND)

    assert decision is not None
    assert "dropped observe: unknown category 'calendar.event'" in decision.rationale
    assert "dropped resolve: unknown item id 'ghost'" in decision.rationale
    assert _operation_event_ids(decision) == ["01JZ0000000000000000000001"]  # the valid op stays


def _seeded_fact() -> MemoryItem:
    spec = DEFAULT_REGISTRY.get("fact")
    claim = Claim(
        text="The sky is blue",
        data={"subject": "sky", "predicate": "colour", "scope": "today"},
    )
    return MemoryItem(
        item_id="fact-1",
        category="fact",
        identity_key=spec.identity_key(claim),
        identity=spec.identity_parts(claim),
        claim=claim,
        confidence=0.5,
        tier=Tier.STM,
        origin=Origin.APP_FACT,
        created_at=NOW,
        last_reinforced_at=NOW,
        provenance=MemoryProvenance(at=NOW, trigger="seed"),
    )


@pytest.mark.anyio
async def test_a_rejected_operation_is_dropped_and_the_rest_commit() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    item = _seeded_fact()
    await state.commit(
        "demo",
        (StateChange(key=f"memory/items/{item.item_id}", value=item.model_dump(mode="json")),),
        COMMIT,
    )
    stub = Stub()
    stub.plan = {
        "operations": [
            {
                "op": "reinforce",
                "item_id": "fact-1",
                "provenance": {"at": NOW.isoformat()},
                "observation": {
                    "category": "fact",
                    "claim": {
                        "text": "The grass is green",
                        "data": {"subject": "grass", "predicate": "colour", "scope": "today"},
                    },
                    "source": {"app": "notes", "event_id": "e"},
                    "observed_at": NOW.isoformat(),
                    "origin": "app_fact",
                },
            },
            {
                "op": "observe",
                "provenance": {"at": NOW.isoformat()},
                "observation": {
                    "category": "episode",
                    "claim": {"text": "kept", "data": {"source": "notes", "occurrence_id": "e"}},
                    "source": {"app": "notes", "event_id": "e"},
                    "observed_at": NOW.isoformat(),
                    "origin": "app_fact",
                },
            },
        ],
        "rationale": "model proposals",
    }

    decision = await pipeline(state, stub).run(EventTrigger("demo", 1, message(1)), BACKGROUND)

    assert decision is not None  # a bad model proposal never fails the trigger
    assert decision.kind is DecisionKind.UPDATE_STATE
    reason = "dropped reinforce: reinforce requires an equivalent claim or a statistic"
    assert reason in decision.rationale
    assert _operation_event_ids(decision) == [message(1).id]  # the valid observe stays
    assert any(
        delta.key.startswith("memory/items/") and delta.value is not None
        for delta in decision.deltas
    )


async def _seed_pending(state: InMemoryStateStore, causes: tuple[str, ...]) -> None:
    entries = [
        {
            "cause_id": cause,
            "cause": {"type": "notes.page_saved", "source_app": "notes", "event_id": cause},
            "diff": [f"surface/hubs/h{index}"],
        }
        for index, cause in enumerate(causes)
    ]
    await state.commit("demo", (StateChange(key=PENDING_KEY, value={"entries": entries}),), COMMIT)


@pytest.mark.anyio
async def test_one_action_pass_reviews_the_whole_batch_and_the_rest_are_noop() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    stub = Stub()
    pipe = pipeline(state, stub)
    causes = ("e1", "e2", "e3")
    await _seed_pending(state, causes)
    version = await state.version("demo")

    first = await pipe.run(
        SurfaceChangedTrigger("demo", (), NOW, version, causes=causes), BACKGROUND
    )
    assert first is not None
    assert stub.generates == 1  # the three surface changes are reviewed in one generate call
    assert any(delta.key == PENDING_KEY for delta in first.deltas)
    await state.commit(
        "demo", tuple(StateChange(delta.key, delta.value) for delta in first.deltas), COMMIT
    )

    again = await pipe.run(
        SurfaceChangedTrigger("demo", (), NOW, version, causes=causes), BACKGROUND
    )
    assert again is not None
    assert again.kind is DecisionKind.NOOP
    assert again.rationale == "Surface already reviewed"
    assert stub.generates == 1


def test_bound_batch_omits_only_metadata_and_restores_real_event_bindings() -> None:
    from ppma.core.pipeline.intake_schema import batch_schema

    event = message(1)
    schema = batch_schema((event,))
    document = schema.model_json_schema()
    definitions = document["$defs"]
    for definition in definitions.values():
        properties = definition.get("properties", {})
        if "op" in properties:
            assert "provenance" not in properties
        if "category" in properties and "claim" in properties:
            assert "source" not in properties
            assert "observed_at" not in properties
    answer = _observe_plan(event.id)
    answer["event_id"] = 0
    operation = answer["operations"][0]
    del operation["provenance"]
    del operation["observation"]["source"]
    del operation["observation"]["observed_at"]
    del operation["observation"]["claim"]["data"]["source"]
    del operation["observation"]["claim"]["data"]["occurrence_id"]
    proposal = schema.model_validate({"plans": [answer]})
    first_operation = proposal.plans[0].operations[0]
    assert isinstance(first_operation, Observe)
    observation = first_operation.observation
    assert proposal.plans[0].event_id == event.id
    assert observation.claim.data["occurrence_id"] == event.id
    assert observation.source.event_id == event.id
    assert observation.source.app == event.source.app
    assert observation.observed_at == event.occurred_at
    assert observation.claim.text == f"page {event.id}"
    # The kernel and ordinary full proposal schema still require metadata.
    assert "provenance" in BatchIntakePlan.model_json_schema()["$defs"]["Observe"]["required"]
    # Another call's source must never leak into this schema's local event bindings.
    other = message(2)
    second = _observe_plan(other.id)
    second["operations"][0]["observation"]["source"] = {"app": "forged", "event_id": event.id}
    second_proposal = batch_schema((other,)).model_validate({"plans": [second]})
    second_operation = second_proposal.plans[0].operations[0]
    assert isinstance(second_operation, Observe)
    assert second_operation.observation.source.event_id == other.id


@pytest.mark.parametrize("event_id", [-1, 1, True])
def test_bound_batch_rejects_an_invalid_wire_index(event_id: Any) -> None:
    from ppma.core.pipeline.intake_schema import batch_schema

    with pytest.raises(ValidationError):
        batch_schema((message(1),)).model_validate({"plans": [{"event_id": event_id}]})
