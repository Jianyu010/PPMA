"""The Core's typed asks: preamble, context blocks, parsing and cost accounting."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import BaseModel

from ppma.common.trace import TRACE_TOKEN
from ppma.core.asking import PREAMBLE, Asks, Cost, instructions, json_block, now_block, text_block
from ppma.core.user_zone import USER_ZONE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import (
    AskAnswer,
    AskRequest,
    Attachment,
    ContextBlock,
    JsonShape,
    TextShape,
)
from ppma.hyper_agent.ports.errors import AnswerShapeError
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 16, 8, 0, tzinfo=UTC)


class Verdict(BaseModel):
    verdict: str
    reason: str = ""


def _clock() -> datetime:
    return NOW


def test_blocks_and_instructions() -> None:
    assert json.loads(now_block(NOW).content) == {"time": NOW.isoformat(), "weekday": "Friday"}
    block = json_block("EVENT", {"b": NOW, "a": 1})
    assert block.content == '{"a": 1, "b": "2026-10-16T08:00:00+00:00"}'
    assert text_block("GUIDE", "play").media_type == "text/plain"
    assert instructions("  Decide.  ").startswith(PREAMBLE)
    assert instructions("Decide.").endswith("\n\nDecide.")


@pytest.mark.anyio
async def test_cache_order_keeps_each_block_and_privacy_label_with_now_last() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    blocks = [
        json_block("NOW", {"time": NOW}),
        ContextBlock("EVENT", "volatile"),
        ContextBlock("SURFACE_INTERNAL", "private", sensitivity=frozenset({"health"})),
        ContextBlock("CATEGORIES", "stable"),
        ContextBlock("SURFACE_EXTERNAL", "public"),
        ContextBlock("VERBS", "verbs"),
        ContextBlock("RECORDS", "records"),
        ContextBlock("TOOLS", "tools"),
        text_block("GUIDE", "guide"),
    ]
    await (
        Asks(agent, clock=_clock)
        .labelled({"general"})
        .json("ingest.gate", "Decide.", "noise?", Verdict, context=blocks)
    )
    context = agent.requests[-1].context
    assert [block.label for block in context] == [
        "CATEGORIES",
        "VERBS",
        "TOOLS",
        "GUIDE",
        "SURFACE_EXTERNAL",
        "SURFACE_INTERNAL",
        "EVENT",
        "RECORDS",
        "NOW",
    ]
    assert {block.label: block.content for block in context} == {
        block.label: block.content for block in blocks
    }
    assert next(block for block in context if block.label == "SURFACE_INTERNAL").sensitivity == (
        frozenset({"health"})
    )


@pytest.mark.anyio
async def test_serialized_core_prefix_is_stable_when_event_and_clock_change() -> None:
    """Check the actual adapter prompt, not just the ordered AskRequest (#783)."""
    from ppma.hyper_agent.adapters.agents._render import render_prompt

    agent = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    asks = Asks(agent, clock=_clock)
    shared = (
        json_block("CATEGORIES", {"fact": "facts"}),
        text_block("SURFACE_EXTERNAL", '[{"id":"e1"}]'),
    )
    for payload, current in (("first", NOW), ("second", NOW.replace(minute=1))):
        await asks.json(
            "ingest.gate",
            "Decide.",
            "noise?",
            Verdict,
            context=(now_block(current), text_block("EVENT", payload), *shared),
        )

    first, second = (render_prompt(request) for request in agent.requests)
    first_prefix, first_event = first.split("### EVENT\n", 1)
    second_prefix, second_event = second.split("### EVENT\n", 1)
    assert first_prefix == second_prefix
    assert first != second
    assert first_event != second_event
    assert first.index("### CATEGORIES") < first.index("### SURFACE_EXTERNAL")
    assert first.index("### SURFACE_EXTERNAL") < first.index("### EVENT")
    assert first.index("### EVENT") < first.index("### NOW")


@pytest.mark.anyio
async def test_text_ask_uses_stable_prefix_and_keeps_question_unchanged() -> None:
    agent = FakeAgent({"converse.reply": "hello"}, clock=_clock)
    await Asks(agent, clock=_clock).text(
        "converse.reply",
        "Reply.",
        "answer me",
        context=[now_block(NOW), text_block("TURN", "hello"), text_block("SURFACE_EXTERNAL", "x")],
    )
    request = agent.requests[-1]
    assert [block.label for block in request.context] == ["SURFACE_EXTERNAL", "TURN", "NOW"]
    assert request.question == "answer me"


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


def test_the_cost_basis_counts_calls_and_tokens_and_no_dollars() -> None:
    answer = AskAnswer(
        text="t",
        json=None,
        options=None,
        calibrated=False,
        provenance=ModelProvenance(adapter="claude_code", model="m", at=NOW),
        usage=Usage(input_tokens=100, output_tokens=7, cost_usd=0.25),
        calls=2,
    )
    ref = Cost().plus(answer).basis()
    assert (ref.kind, ref.ref) == ("cost", "calls=2 in=100 out=7")


def _answer(adapter: str, model: str | None, calls: int = 1) -> AskAnswer:
    return AskAnswer(
        text="t",
        json=None,
        options=None,
        calibrated=False,
        provenance=ModelProvenance(adapter=adapter, model=model, at=NOW),
        usage=Usage(input_tokens=1, output_tokens=1),
        calls=calls,
    )


def test_cost_names_each_answering_agent_once_in_first_answer_order() -> None:
    gate = Cost().plus(_answer("record:claude_code", "claude-sonnet-5-5"))
    extract = gate.plus(_answer("record:claude_code", "claude-sonnet-5-5"))
    mixed = extract.add(Cost().plus(_answer("replay:claude_code", "claude-haiku-5-5")))
    mixed = mixed.plus(_answer("fake", None))
    assert [(ref.kind, ref.ref) for ref in mixed.refs()] == [
        ("cost", "calls=4 in=4 out=4"),
        ("model", "record:claude_code/claude-sonnet-5-5"),
        ("model", "replay:claude_code/claude-haiku-5-5"),
        ("model", "fake"),
    ]


def test_a_decision_with_no_answer_names_no_agent() -> None:
    assert [ref.kind for ref in Cost().refs()] == ["cost"]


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


@pytest.mark.anyio
async def test_labelled_asks_stamp_nested_content_without_downgrading_explicit_labels() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    asks = Asks(agent, clock=_clock).labelled({"general"})
    await asks.json(
        "ingest.gate",
        "Decide.",
        "noise?",
        Verdict,
        context=(
            now_block(NOW),
            ContextBlock("SECRET", "sensitive", sensitivity=frozenset({"health"})),
        ),
        attachments=(
            Attachment("public.txt", "text/plain", data=b"public"),
            Attachment(
                "private.pdf",
                "application/pdf",
                uri="file:///private/document.pdf",
                sensitivity=frozenset({"financial"}),
            ),
        ),
    )
    request = agent.requests[-1]
    assert request.sensitivity == frozenset({"general"})
    assert [block.sensitivity for block in request.context] == [
        frozenset({"health"}),
        frozenset({"general"}),
    ]
    assert [item.sensitivity for item in request.attachments] == [
        frozenset({"general"}),
        frozenset({"financial"}),
    ]


@pytest.mark.anyio
async def test_ask_latency_logs_tasks_not_prompts_or_private_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = FakeAgent(
        {"ingest.gate": {"verdict": "digest", "reason": "new"}, "converse.reply": "ok"},
        clock=_clock,
    )
    asks = Asks(agent, clock=_clock)
    with caplog.at_level(logging.INFO, logger="ppma.core.asking"):
        await asks.json("ingest.gate", "secret instructions", "private question", Verdict)
        await asks.text("converse.reply", "secret instructions", "private question")

    logged = [r.getMessage() for r in caplog.records if r.name == "ppma.core.asking"]
    assert len(logged) == 2
    assert "core ask completed task=ingest.gate wall_s=" in logged[0]
    assert "core ask completed task=converse.reply wall_s=" in logged[1]
    assert all("calls=1 input_tokens=" in line and "output_tokens=" in line for line in logged)
    # #776: the fake engine reports no prompt cache, so its cache counts are unknown, not zero.
    assert all("cache_read_tokens=unknown cache_write_tokens=unknown" in line for line in logged)
    assert not any("secret" in line or "private question" in line for line in logged)


@pytest.mark.anyio
async def test_ask_failure_logs_only_exception_type_and_preserves_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    failure = TimeoutError("private response details")
    agent = FakeAgent({"converse.reply": failure}, clock=_clock)
    with (
        caplog.at_level(logging.WARNING, logger="ppma.core.asking"),
        pytest.raises(TimeoutError) as exc,
    ):
        await Asks(agent, clock=_clock).text("converse.reply", "secret", "private question")
    assert exc.value is failure
    messages = [r.getMessage() for r in caplog.records if r.name == "ppma.core.asking"]
    assert len(messages) == 1
    assert "core ask failed task=converse.reply wall_s=" in messages[0]
    assert "error_type=TimeoutError" in messages[0]
    assert "private" not in messages[0]


@pytest.mark.anyio
async def test_cancelled_ask_logs_time_and_propagates_cancellation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cancelled = asyncio.CancelledError("private cancellation details")
    agent = FakeAgent({"converse.reply": cancelled}, clock=_clock)
    with (
        caplog.at_level(logging.WARNING, logger="ppma.core.asking"),
        pytest.raises(asyncio.CancelledError) as exc,
    ):
        await Asks(agent, clock=_clock).text("converse.reply", "private prompt", "question")
    assert exc.value is cancelled
    messages = [r.getMessage() for r in caplog.records if r.name == "ppma.core.asking"]
    assert len(messages) == 1
    assert "core ask failed task=converse.reply wall_s=" in messages[0]
    assert "error_type=CancelledError" in messages[0]
    assert "private" not in messages[0]


@pytest.mark.anyio
async def test_concurrent_model_asks_keep_trace_tokens_task_local(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asks = Asks(FakeAgent({"converse.reply": "ok"}, clock=_clock), clock=_clock)

    async def traced(token: str) -> None:
        scope = TRACE_TOKEN.set(token)
        try:
            await asyncio.sleep(0)
            await asks.text("converse.reply", "secret", "private answer")
        finally:
            TRACE_TOKEN.reset(scope)

    with caplog.at_level(logging.INFO, logger="ppma.core.asking"):
        await asyncio.gather(traced("a" * 16), traced("b" * 16))
        await asks.text("converse.reply", "secret", "private answer")
    messages = [r.getMessage() for r in caplog.records if r.name == "ppma.core.asking"]
    assert len(messages) == 3
    assert "token=" + "a" * 16 in messages[0]
    assert "token=" + "b" * 16 in messages[1]
    assert "token=none" in messages[2]
    assert "private answer" not in "\n".join(messages)


@pytest.mark.anyio
async def test_asks_show_times_in_the_users_zone() -> None:
    """#668: NOW, every block and the question read in the user's zone, with its offset."""
    agent = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    token = USER_ZONE.set(ZoneInfo("Asia/Shanghai"))
    try:
        await Asks(agent, clock=_clock).json(
            "ingest.gate",
            "Decide.",
            "anything before 2026-10-16T09:00:00+00:00?",
            Verdict,
            context=(now_block(NOW), json_block("EVENT", {"occurred_at": NOW})),
        )
    finally:
        USER_ZONE.reset(token)
    request = agent.requests[-1]
    assert json.loads(request.context[-1].content) == {
        "time": "2026-10-16T16:00:00+08:00",
        "weekday": "Friday",
    }
    assert request.context[0].content == '{"occurred_at": "2026-10-16T16:00:00+08:00"}'
    assert request.question == "anything before 2026-10-16T17:00:00+08:00?"
    assert request.instructions.startswith(instructions("Decide."))
    assert "Asia/Shanghai" in request.instructions


@pytest.mark.anyio
async def test_asks_in_utc_are_unchanged() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    token = USER_ZONE.set(ZoneInfo("UTC"))
    try:
        await Asks(agent, clock=_clock).json(
            "ingest.gate", "Decide.", "noise?", Verdict, context=[now_block(NOW)]
        )
    finally:
        USER_ZONE.reset(token)
    request = agent.requests[-1]
    assert request.instructions == instructions("Decide.")
    assert request.context[0].content == now_block(NOW).content


def test_now_names_the_weekday_in_the_users_zone() -> None:
    # #688: without it a reasoning model spent its reasoning working the weekday out by hand.
    late = datetime(2026, 10, 18, 20, 0, tzinfo=UTC)  # Sunday in UTC, Monday in Shanghai
    assert json.loads(now_block(late).content)["weekday"] == "Sunday"
    token = USER_ZONE.set(ZoneInfo("Asia/Shanghai"))
    try:
        assert json.loads(now_block(late).content) == {
            "time": late.isoformat(),  # localised with the rest of the request when sent
            "weekday": "Monday",
        }
    finally:
        USER_ZONE.reset(token)
