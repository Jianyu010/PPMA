"""The existing Core ask and Mission harness are the two protocol edges (#412)."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict

from ppma.core.asking import Asks
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WORKSPACE_RULE, WorkspaceHarness
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskBudget,
    Budget,
    ContextBlock,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    JsonShape,
)

NOW = datetime(2026, 10, 21, 0, 0, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


class _Gate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["digest", "noise"]


def test_core_ask_preserves_owner_fields_and_honest_metadata() -> None:
    engine = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    context = (ContextBlock("EVENT", '{"id":"e-1"}'),)
    parsed, answer = asyncio.run(
        Asks(engine, clock=_clock)
        .labelled({"general"})
        .json(
            "ingest.gate",
            "Core framing",
            "Digest?",
            _Gate,
            context=context,
            budget=AskBudget(max_seconds=30),
        )
    )
    assert parsed.verdict == "digest"
    assert answer.json == {"verdict": "digest"}
    assert not answer.calibrated
    assert (answer.provenance.adapter, answer.calls) == ("fake", 1)
    assert len(engine.requests) == 1
    request = engine.requests[0]
    assert (request.task, request.question, request.budget.max_seconds) == (
        "ingest.gate",
        "Digest?",
        30,
    )
    assert request.sensitivity == frozenset({"general"})
    assert request.context[0].sensitivity == frozenset({"general"})
    assert context[0].sensitivity is None, "stamping may not mutate the caller's input"


def test_off_shape_core_answer_cannot_be_returned_as_success() -> None:
    engine = FakeAgent({"ingest.gate": {"verdict": "invented"}}, clock=_clock)
    with pytest.raises(AnswerShapeError):
        asyncio.run(
            Asks(engine, clock=_clock)
            .labelled({"general"})
            .json("ingest.gate", "Framing", "Digest?", _Gate)
        )
    assert len(engine.requests) == 1


def _envelope(workspace: Path, context: tuple[ContextItem, ...]) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="dispatch-412",
        goal="Draft the requested follow-up",
        completion_criteria=("Produce a draft",),
        context=context,
        tool_scope=("mail.send",),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=workspace,
        sensitivity=frozenset({"general"}),
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def test_both_mission_harnesses_render_the_cores_framing_and_answer_shape(
    tmp_path: Path,
) -> None:
    """ADR-0028 decision 4 (#763): the Core owns the framing and the shape; no harness writes
    task text. The workspace harness adds only its own sandbox rule and ``artifacts`` field."""
    ask_engine = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    workspace_engine = FakeAgent(
        {"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock
    )
    envelope = _envelope(tmp_path, ())
    asyncio.run(AskHarness(ask_engine, clock=_clock).run(envelope))
    asyncio.run(
        WorkspaceHarness(lambda _: workspace_engine, clock=_clock).run(
            replace(envelope, workspace=tmp_path)
        )
    )

    asked = ask_engine.requests[0]
    assert asked.instructions == MISSION_FRAMING
    assert isinstance(asked.shape, JsonShape)
    assert asked.shape.schema == MISSION_ANSWER_SCHEMA

    works = workspace_engine.requests[0]
    assert works.instructions == f"{MISSION_FRAMING}\n\n{WORKSPACE_RULE}"
    assert isinstance(works.shape, JsonShape)
    assert (
        works.shape.schema["properties"]["outcome"]
        == MISSION_ANSWER_SCHEMA["properties"]["outcome"]
    )
    assert "artifacts" in works.shape.schema["properties"]


def test_mission_output_context_is_staged_without_side_effects(tmp_path: Path) -> None:
    engine = FakeAgent(
        {
            "mission.run": {
                "outcome": "completed",
                "report": "Proposed a draft.",
                "evidence": ["event:e-1"],
                "proposed": {
                    "commands": [{"target": "mail", "type": "mail.send", "args": {"text": "Draft"}}]
                },
            }
        },
        clock=_clock,
    )
    envelope = _envelope(tmp_path, (ContextItem("event:e-1", "Approved excerpt"),))
    result = asyncio.run(AskHarness(engine, clock=_clock).run(envelope))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.evidence == ("event:e-1",)
    assert result.proposed_delta is not None
    assert result.proposed_delta["commands"][0]["target"] == "mail"
    assert result.provenance.adapter == "ask:fake"
    assert list(tmp_path.iterdir()) == [], "the harness only stages a proposal"
    assert engine.requests[0].tools == (), "app Commands are not executable agent tools"
    assert envelope.context[0].content == "Approved excerpt"


def test_later_mission_context_is_only_what_caller_supplied(tmp_path: Path) -> None:
    engine = FakeAgent(clock=_clock)
    harness = AskHarness(engine, clock=_clock)
    first = _envelope(tmp_path, (ContextItem("first", "Earlier fact"),))
    second = replace(first, context=(ContextItem("second", "New fact"),))
    asyncio.run(harness.run(first))
    asyncio.run(harness.run(second))
    one, two = engine.requests
    assert json.loads(next(b for b in one.context if b.label == "CONTEXT").content) == {
        "first": "Earlier fact"
    }
    assert json.loads(next(b for b in two.context if b.label == "CONTEXT").content) == {
        "second": "New fact"
    }
    assert second.transcript == ()
