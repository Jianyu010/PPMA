"""Which slot answers an ask follows its service class (#154)."""

from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports import (
    AnswerShape,
    AskAnswer,
    AskRequest,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    Task,
    TextShape,
    Usage,
)


class _Named:
    """An engine whose provenance names the slot, so a test can see which one answered."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def ask(self, request: AskRequest) -> AskAnswer:
        return AskAnswer(
            text=None,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.name, model=self.name, at=datetime(2026, 10, 28, tzinfo=UTC)
            ),
            usage=Usage(input_tokens=1, output_tokens=1, cost_usd=0.0),
        )


async def _answered_by(task: str, shape: AnswerShape) -> str:
    """The slot that answers ``task`` in ``shape``, both slots connected."""
    runtime = RuntimeAgent()
    runtime.replace("main", _Named("main"))
    runtime.replace("system1", _Named("system1"))
    answer = await runtime.ask(AskRequest(task=task, instructions="i", question="q", shape=shape))
    return answer.provenance.adapter


@pytest.mark.anyio
async def test_the_ingestors_gate_is_answered_by_the_system1_slot() -> None:
    """Its answer is a JSON document, and the event behind it is what waits (#154)."""
    assert await _answered_by(Task.INGEST_GATE, JsonShape({"type": "object"})) == "system1"


@pytest.mark.anyio
async def test_the_ingest_work_a_gate_starts_is_answered_by_the_main_slot() -> None:
    """Extraction is open work: only the gate is listed, not every ingest ask."""
    assert await _answered_by(Task.INGEST_EXTRACT, JsonShape({"type": "object"})) == "main"


@pytest.mark.anyio
async def test_a_closed_choice_is_answered_by_the_system1_slot() -> None:
    """The shape rule still holds for the exit check, which asks no JSON."""
    assert await _answered_by(Task.COMMAND_EXIT_CHECK, OptionsShape(("keep", "drop"))) == "system1"


@pytest.mark.anyio
async def test_free_text_is_answered_by_the_main_slot() -> None:
    assert await _answered_by(Task.CONVERSE_REPLY, TextShape()) == "main"
