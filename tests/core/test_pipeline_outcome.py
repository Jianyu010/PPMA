"""PPMA#219: an app's answer is kept on its command record for the action review."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.core.pipeline import Pipeline
from ppma.core.triggers import BACKGROUND, EventTrigger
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
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


class StubInference:
    """Intake proposes nothing; the outcome bookkeeping under test still runs."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        return Extraction(
            value=schema.model_validate({}),
            confidence=None,
            calibrated=False,
            provenance=PROVENANCE,
        )

    async def generate(self, request: GenerateRequest) -> Generation:
        return Generation(text="{}", usage=Usage(), provenance=PROVENANCE)

    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value=request.options[0],
            probabilities={option: 1.0 for option in request.options},
            calibrated=True,
            provenance=PROVENANCE,
        )

    async def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        yield ""


def outcome(
    *,
    causation_id: str = "cmd-1",
    result: Any = None,
    message_id: str = "01JZ0000000000000000000099",
) -> Message:
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type="command.outcome",
        space="demo",
        source=Source(app="calendar", app_version="0.1.0"),
        occurred_at=NOW,
        causation_id=causation_id,
        payload={"status": "executed", "path": "auto", "result": result},
    )


async def state_with_command(command_id: str = "cmd-1") -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        "demo",
        (
            StateChange(
                key=f"commands/{command_id}",
                value={"command_id": command_id, "hub_id": "h1", "target": "calendar"},
            ),
        ),
        COMMIT,
    )
    return state


async def intake(state: InMemoryStateStore, message: Message) -> Any:
    inference = StubInference()
    decision = await Pipeline(state, inference, inference, inference, clock=lambda: NOW).run(
        EventTrigger("demo", 1, message), BACKGROUND
    )
    assert decision is not None
    return decision


@pytest.mark.anyio
async def test_an_outcome_keeps_its_result_on_the_command_record() -> None:
    state = await state_with_command()
    decision = await intake(state, outcome(result={"answer": "yes"}))

    (record,) = [delta for delta in decision.deltas if delta.key == "commands/cmd-1"]
    assert record.value["command_id"] == "cmd-1"
    assert record.value["hub_id"] == "h1"
    assert record.value["outcome"] == {
        "status": "executed",
        "path": "auto",
        "result": {"answer": "yes"},
        "outcome_id": "01JZ0000000000000000000099",
        "at": NOW.isoformat(),
    }


@pytest.mark.anyio
async def test_an_outcome_for_an_unknown_command_adds_no_command_delta() -> None:
    state = await state_with_command("cmd-1")
    decision = await intake(state, outcome(causation_id="missing"))

    assert not [delta for delta in decision.deltas if delta.key == "commands/missing"]
