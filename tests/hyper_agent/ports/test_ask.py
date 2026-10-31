"""Tests for the ``ask`` port value types and Protocol in ``ppma.hyper_agent.ports.ask``."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.ports import (
    Agent,
    AnswerShapeError,
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    PermanentInferenceError,
    TextShape,
    ToolSpec,
    Usage,
    is_transient,
)
from ppma.hyper_agent.ports.types import ExecutionProgress


def _provenance() -> ModelProvenance:
    return ModelProvenance(adapter="fake", model=None, at=datetime.now(UTC))


class EchoAgent:
    @property
    def name(self) -> str:
        return "echo"

    async def ask(self, request: AskRequest) -> AskAnswer:
        return AskAnswer(
            text=request.question,
            json=None,
            options=None,
            calibrated=False,
            provenance=_provenance(),
            usage=Usage(),
        )


async def use_agent(agent: Agent, request: AskRequest) -> AskAnswer:
    return await agent.ask(request)


def test_agent_protocol_runs() -> None:
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    answer = asyncio.run(use_agent(EchoAgent(), request))
    assert answer.text == "q"
    assert answer.calls == 1
    assert answer.calibrated is False


def test_request_defaults() -> None:
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    assert request.context == ()
    assert request.attachments == ()
    assert request.tools == ()
    assert request.budget == AskBudget()
    # None leaves the per-ask wall limit to the deployment (120 s, or --agent-timeout; #564).
    assert request.budget.max_seconds is None
    assert request.budget.max_tokens is None
    assert request.deadline is None


def test_request_is_frozen() -> None:
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    with pytest.raises(AttributeError):
        request.task = "other"  # type: ignore[misc]


def test_progress_is_diagnostics_not_request_identity() -> None:
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    running = replace(request, progress=ExecutionProgress())
    assert running == request
    assert hash(running) == hash(request)


def test_context_block_defaults_to_json() -> None:
    block = ContextBlock(label="NOW", content='"2026-10-16T08:00:00Z"')
    assert block.media_type == "application/json"
    assert ContextBlock("GUIDE", "text", media_type="text/plain").media_type == "text/plain"


def test_attachment_requires_exactly_one_of_data_or_uri() -> None:
    assert Attachment("a.txt", "text/plain", data=b"x").data == b"x"
    assert Attachment("a.txt", "text/plain", uri="file:///a").uri == "file:///a"
    with pytest.raises(ValueError, match="exactly one"):
        Attachment("a.txt", "text/plain")
    with pytest.raises(ValueError, match="exactly one"):
        Attachment("a.txt", "text/plain", data=b"x", uri="file:///a")


def test_options_shape_requires_two_unique_options() -> None:
    assert OptionsShape(("a", "b")).options == ("a", "b")
    with pytest.raises(ValueError, match="at least two"):
        OptionsShape(("a",))
    with pytest.raises(ValueError, match="unique"):
        OptionsShape(("a", "a"))


def test_options_shape_abstain_is_one_of_the_options() -> None:
    """#155: the abstain label is in the closed set, so a model cannot invent another one."""
    assert OptionsShape(("attend", "ignore", "unsure"), abstain="unsure").abstain == "unsure"
    assert OptionsShape(("a", "b")).abstain is None
    with pytest.raises(ValueError, match="abstain must be one of options"):
        OptionsShape(("a", "b"), abstain="unsure")


def test_json_shape_holds_the_schema() -> None:
    shape = JsonShape({"type": "object"})
    assert shape.schema == {"type": "object"}


def test_tool_spec_and_budget() -> None:
    tool = ToolSpec(name="mail.send", description="send", schema={"type": "object"})
    assert tool.name == "mail.send"
    budget = AskBudget(max_seconds=5.0, max_tokens=10, max_cost_usd=0.1)
    assert (budget.max_seconds, budget.max_tokens, budget.max_cost_usd) == (5.0, 10, 0.1)


def test_answer_shape_error_is_permanent() -> None:
    error = AnswerShapeError("broken")
    assert isinstance(error, PermanentInferenceError)
    assert not is_transient(error)
