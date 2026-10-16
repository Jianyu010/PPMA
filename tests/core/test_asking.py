"""The Core's typed asks: preamble, context blocks, parsing and cost accounting."""

import json
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from ppma.core.asking import PREAMBLE, Asks, Cost, instructions, json_block, now_block, text_block
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest, JsonShape, TextShape
from ppma.hyper_agent.ports.errors import AnswerShapeError

NOW = datetime(2026, 10, 16, 8, 0, tzinfo=UTC)


class Verdict(BaseModel):
    verdict: str
    reason: str = ""


def _clock() -> datetime:
    return NOW


def test_blocks_and_instructions() -> None:
    assert now_block(NOW).content == json.dumps(NOW.isoformat())
    block = json_block("EVENT", {"b": NOW, "a": 1})
    assert block.content == '{"a": 1, "b": "2026-10-16T08:00:00+00:00"}'
    assert text_block("GUIDE", "play").media_type == "text/plain"
    assert instructions("  Decide.  ").startswith(PREAMBLE)
    assert instructions("Decide.").endswith("\n\nDecide.")


@pytest.mark.anyio
async def test_json_ask_parses_and_counts() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "digest", "reason": "new"}}, clock=_clock)
    asks = Asks(agent, clock=_clock)
    parsed, answer = await asks.json(
        "ingest.gate", "Decide.", "noise?", Verdict, context=[now_block(NOW)]
    )
    assert parsed.verdict == "digest"
    request = agent.requests[-1]
    assert isinstance(request, AskRequest)
    assert isinstance(request.shape, JsonShape)
    assert request.instructions.startswith(PREAMBLE)
    assert request.context[0].label == "NOW"
    cost = Cost().plus(answer)
    assert cost.calls >= 1
    assert cost.basis().kind == "cost"
    assert cost.add(cost).calls == 2 * cost.calls


@pytest.mark.anyio
async def test_json_ask_that_fails_the_model_is_a_shape_error() -> None:
    class Strict(BaseModel):
        verdict: int

    agent = FakeAgent({"ingest.gate": lambda request: {"verdict": "digest"}}, clock=_clock)
    asks = Asks(agent, clock=_clock)
    with pytest.raises(AnswerShapeError):
        await asks.json("ingest.gate", "Decide.", "noise?", Strict)


@pytest.mark.anyio
async def test_text_ask() -> None:
    agent = FakeAgent({"converse.reply": "hello"}, clock=_clock)
    text, _ = await Asks(agent, clock=_clock).text("converse.reply", "Reply.", "hi?")
    assert text == "hello"
    assert isinstance(agent.requests[-1].shape, TextShape)
