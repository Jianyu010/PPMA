"""PPMA#250: the user's answer to an ask always surfaces, like a user request (PPMA#141).

The inference adapter here proposes nothing (or, in one case, an observation that does not move the
surface), so the core rule itself must surface the answer.
"""

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.epistemic._pipeline_plans import IntakePlan
from ppma.epistemic.decisions import ActivationDecision
from ppma.epistemic.pipeline import Pipeline
from ppma.epistemic.triggers import BACKGROUND, EventTrigger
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
from ppma.memory.item import Claim
from ppma.memory.observation import Observation
from ppma.memory.operations import Observe
from ppma.memory.types import Provenance, SourceRef
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


class StubInference:
    """Intake proposes nothing; the answered-ask core rule still runs."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        del content, task
        return Extraction(
            value=schema.model_validate({}),
            confidence=None,
            calibrated=False,
            provenance=PROVENANCE,
        )

    async def generate(self, request: GenerateRequest) -> Generation:
        del request
        return Generation(text="{}", usage=Usage(), provenance=PROVENANCE)

    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value=request.options[0],
            probabilities={option: 1.0 for option in request.options},
            calibrated=True,
            provenance=PROVENANCE,
        )

    async def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        del request
        yield ""


class ObservingInference(StubInference):
    """For intake, observe the outcome as the model's own new episode (as the built-in does)."""

    def __init__(self, message: Message) -> None:
        self._message = message

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        if task != "memory.interpret":
            return await super().extract(content, schema, task=task)
        plan = IntakePlan(
            operations=[
                Observe(
                    observation=Observation(
                        category="episode",
                        claim=Claim(
                            text="model episode",
                            data={
                                "source": self._message.source.app,
                                "occurrence_id": self._message.id,
                                "event_id": self._message.id,
                            },
                        ),
                        source=SourceRef(
                            app=self._message.source.app,
                            event_id=self._message.id,
                            kind="outcome",
                        ),
                        observed_at=NOW,
                    ),
                    provenance=Provenance(at=NOW, trigger=self._message.id),
                )
            ]
        )
        return Extraction(
            value=schema.model_validate(plan.model_dump()),
            confidence=None,
            calibrated=False,
            provenance=PROVENANCE,
        )


def ask_outcome(
    *,
    status: str = "executed",
    path: str = "asked",
    answer: str = "yes",
    causation_id: str = "cmd-1",
) -> Message:
    return Message(
        id="01JZ0000000000000000000099",
        kind=Kind.EVENT,
        type="command.outcome",
        space="demo",
        source=Source(app="megaentrance", app_version="0.1.0"),
        occurred_at=NOW,
        causation_id=causation_id,
        payload={
            "status": status,
            "path": path,
            "result": {"answer": answer, "option_index": 0},
        },
    )


async def state_with_command(hub_id: str | None = None) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    command: dict[str, Any] = {
        "command_id": "cmd-1",
        "target": "megaentrance",
        "args": {"question": "Which day?", "options": ["sat", "sun"]},
    }
    changes = [StateChange(key="commands/cmd-1", value=command)]
    if hub_id is not None:
        command["hub_id"] = hub_id
        hub = Hub(
            hub_id=hub_id,
            summary="the ask hub",
            i0=0.8,
            t0=NOW,
            provenance=Provenance(at=NOW, trigger="seed"),
        )
        changes.append(StateChange(key=f"surface/hubs/{hub_id}", value=hub.model_dump(mode="json")))
    await state.commit("demo", tuple(changes), COMMIT)
    return state


async def run(state: InMemoryStateStore, message: Message) -> ActivationDecision:
    inference = StubInference()
    decision = await Pipeline(state, inference, inference, inference, clock=lambda: NOW).run(
        EventTrigger("demo", 1, message), BACKGROUND
    )
    assert decision is not None
    return decision


def items(decision: ActivationDecision) -> list[Mapping[str, Any]]:
    return [
        delta.value
        for delta in decision.deltas
        if delta.key.startswith("memory/items/") and delta.value is not None
    ]


@pytest.mark.anyio
async def test_an_answered_ask_surfaces_as_an_episode_without_a_hub() -> None:
    state = await state_with_command()
    decision = await run(state, ask_outcome(answer="Saturday"))

    (item,) = items(decision)
    assert item["category"] == "episode"
    assert item["claim"]["text"] == "user answered: Saturday"
    data = item["claim"]["data"]
    assert data["command_id"] == "cmd-1"
    assert data["result"] == {"answer": "Saturday", "option_index": 0}
    assert data["question"] == "Which day?"
    assert data["options"] == ["sat", "sun"]

    hubs = [
        delta
        for delta in decision.deltas
        if delta.key.startswith("surface/hubs/") and delta.value is not None
    ]
    assert hubs, "an answered ask with no hub spawns a surfacing hub"
    pending = next(delta for delta in decision.deltas if delta.key == "surface/pending")
    assert pending.value is not None
    assert pending.value["entries"][0]["cause"]["type"] == "command.outcome"


@pytest.mark.anyio
async def test_an_answered_ask_attaches_to_the_asks_hub() -> None:
    state = await state_with_command(hub_id="h1")
    decision = await run(state, ask_outcome())

    (item,) = items(decision)
    hub_deltas = {
        delta.key: delta.value
        for delta in decision.deltas
        if delta.key.startswith("surface/hubs/") and delta.value is not None
    }
    assert set(hub_deltas) == {"surface/hubs/h1"}, "no new hub is spawned"
    attached = hub_deltas["surface/hubs/h1"]["items"]
    assert any(entry["item_id"] == item["item_id"] for entry in attached)
    pending = next(delta for delta in decision.deltas if delta.key == "surface/pending")
    assert pending.value is not None
    assert "surface/hubs/h1" in pending.value["entries"][0]["diff"]


@pytest.mark.anyio
async def test_a_plan_that_observes_the_answer_adds_no_duplicate() -> None:
    state = await state_with_command()
    message = ask_outcome()
    inference = ObservingInference(message)
    decision = await Pipeline(state, inference, inference, inference, clock=lambda: NOW).run(
        EventTrigger("demo", 1, message), BACKGROUND
    )
    assert decision is not None
    operations = next(
        delta for delta in decision.deltas if delta.key.startswith("memory/operations/")
    )
    assert operations.value is not None
    observes = [op for op in operations.value["operations"] if op["op"] == "observe"]
    assert len(observes) == 1, "the core must not add a second observation of the same outcome"


@pytest.mark.anyio
@pytest.mark.parametrize(("status", "path"), [("dismissed", "asked"), ("expired", "asked")])
async def test_a_non_executed_ask_outcome_adds_no_episode(status: str, path: str) -> None:
    state = await state_with_command()
    decision = await run(state, ask_outcome(status=status, path=path))
    assert items(decision) == []
