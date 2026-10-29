"""The Core's typed asks: preamble, context blocks, parsing and cost accounting."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import BaseModel

from ppma.common.profiling import ProfilingWiring, UsageStatus
from ppma.common.trace import TRACE_TOKEN
from ppma.core.asking import (
    CHOICE_PREAMBLE,
    PREAMBLE,
    Asks,
    Cost,
    Reduction,
    Withheld,
    instructions,
    json_block,
    now_block,
    text_block,
)
from ppma.core.user_zone import USER_ZONE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskRequest,
    Attachment,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    AttachmentError,
    NotClearedError,
    UnverifiableBudgetError,
)
from ppma.hyper_agent.ports.service import ServiceClass, service_class
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.profiling_support import RecordingProfiler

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


# --- A refused ask, retried once with less (#447, ADR-0033 decision 9) ---------------------


class _Refusing:
    """An agent that refuses every ask before sending, naming the same labels (#159)."""

    def __init__(self, missing: frozenset[str] = frozenset({"health"})) -> None:
        self.requests: list[AskRequest] = []
        self._missing = missing

    @property
    def name(self) -> str:
        return "refusing"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        raise NotClearedError(
            "refused", engine="refusing", level="cloud", missing=self._missing, task=request.task
        )


class _Part:
    """A reducible part whose reduced rendering the test fixes (#447)."""

    def __init__(
        self,
        blocks: tuple[ContextBlock, ...],
        labels: frozenset[str],
        reduced: tuple[tuple[ContextBlock, ...], frozenset[str], Withheld],
    ) -> None:
        self._blocks = blocks
        self._labels = labels
        self._reduced = reduced
        self.allowed: frozenset[str] | None = None

    @property
    def blocks(self) -> tuple[ContextBlock, ...]:
        return self._blocks

    @property
    def labels(self) -> frozenset[str]:
        return self._labels

    sliced = False
    """The part is the whole surface, so a stage tells the model nothing (#1114)."""

    def less(
        self, allowed: frozenset[str]
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        self.allowed = allowed
        return self._reduced


HEALTH_BLOCK = ContextBlock("SURFACE_INTERNAL", '[{"id":"e-health"}]')
MEAL_BLOCK = ContextBlock("SURFACE_EXTERNAL", '[{"id":"e-meal"}]')
LEFT_OUT = Withheld(labels=("health",), entries=("e-health",))


def _reduced() -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
    return ((MEAL_BLOCK,), frozenset({"general"}), LEFT_OUT)


def _part(labels: frozenset[str] = frozenset({"health"})) -> _Part:
    return _Part((HEALTH_BLOCK,), labels, _reduced())


async def _refused(labels: frozenset[str] | None, refused: _Refusing, **extra: Any) -> None:
    """Ask past ``refused`` (labelled ``labels``, or unstamped) and expect the refusal.

    ``extra`` is a keyword of ``json`` (an attachment, a history, ``reduction`` overrides)."""
    reduction = extra.pop("reduction", Reduction(part=_part()))
    asks = Asks(refused, clock=_clock)
    if labels is not None:
        asks = asks.labelled(labels)
    with pytest.raises(NotClearedError):
        await asks.json(
            "ingest.gate",
            "Decide.",
            "noise?",
            Verdict,
            context=(now_block(NOW), HEALTH_BLOCK),
            reduction=reduction,
            **extra,
        )


@pytest.mark.anyio
async def test_a_refused_ask_is_retried_once_with_less_and_says_what_it_left_out() -> None:
    inner = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    part = _part()
    recorded: list[Withheld] = []
    answer, _raw = await (
        Asks(ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD)), clock=_clock)
        .labelled({"general", "health"})
        .json(
            "ingest.gate",
            "Decide.",
            "noise?",
            Verdict,
            context=(now_block(NOW), HEALTH_BLOCK),
            reduction=Reduction(part=part, record=recorded.append),
        )
    )
    assert answer.verdict == "digest"
    assert recorded == [LEFT_OUT]
    assert part.allowed == frozenset({"general"})
    assert len(inner.requests) == 1, "the refused ask was never sent; only the retry was"
    sent = inner.requests[0]
    assert sent.sensitivity == frozenset({"general"})
    assert [block.label for block in sent.context] == ["SURFACE_EXTERNAL", "NOW"]
    assert "e-health" not in "".join(block.content for block in sent.context)


@pytest.mark.anyio
async def test_a_retry_reports_what_it_may_carry_to_the_next_ask() -> None:
    inner = FakeAgent({"ingest.gate": {"verdict": "digest"}}, clock=_clock)
    sent: list[frozenset[str]] = []
    await (
        Asks(ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD)), clock=_clock)
        .labelled({"general", "health"})
        .json(
            "ingest.gate",
            "Decide.",
            "noise?",
            Verdict,
            context=(now_block(NOW), HEALTH_BLOCK),
            reduction=Reduction(part=_part(), sent=sent.append),
        )
    )
    assert sent == [frozenset({"general"})], "what a later ask rests on is the retry's own labels"


@pytest.mark.anyio
async def test_a_second_refusal_propagates_and_the_core_retries_at_most_once() -> None:
    refusing = _Refusing()
    await _refused(frozenset({"general", "health"}), refusing)
    assert len(refusing.requests) == 2


@pytest.mark.anyio
async def test_an_unstamped_ask_is_never_retried() -> None:
    refusing = _Refusing()
    await _refused(None, refusing)
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_an_attachment_keeps_the_refusal() -> None:
    refusing = _Refusing()
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        attachments=(Attachment(name="labs.pdf", mime_type="application/pdf", data=b"%PDF"),),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_history_keeps_the_refusal() -> None:
    refusing = _Refusing()
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        history=(HistoryMessage(role="user", text="earlier"),),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_missing_label_the_part_does_not_carry_is_never_retried() -> None:
    refusing = _Refusing()
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        reduction=Reduction(part=_part(frozenset({"general"}))),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_fixed_label_the_engine_may_not_see_is_never_retried() -> None:
    refusing = _Refusing()
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        reduction=Reduction(part=_part(), fixed=frozenset({"health"})),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_part_that_drops_nothing_is_never_retried() -> None:
    refusing = _Refusing()
    nothing_dropped = ((MEAL_BLOCK,), frozenset({"general"}), Withheld(labels=("health",)))
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        reduction=Reduction(part=_Part((HEALTH_BLOCK,), frozenset({"health"}), nothing_dropped)),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_retry_that_would_still_carry_the_label_is_never_sent() -> None:
    refusing = _Refusing()
    still_private = (
        (ContextBlock("SURFACE_INTERNAL", "still private", sensitivity=frozenset({"health"})),),
        frozenset({"general"}),
        LEFT_OUT,
    )
    await _refused(
        frozenset({"general", "health"}),
        refusing,
        reduction=Reduction(part=_Part((HEALTH_BLOCK,), frozenset({"health"}), still_private)),
    )
    assert len(refusing.requests) == 1


@pytest.mark.anyio
async def test_a_text_ask_carries_the_deadline_it_was_given() -> None:
    """#773 §15: an interactive reply's ask is cut at the bound the turn inherited."""
    agent = FakeAgent({"converse.reply": "hello"}, clock=_clock)
    deadline = datetime(2026, 10, 23, 12, 0, 30, tzinfo=UTC)
    await Asks(agent, clock=_clock).text("converse.reply", "Reply.", "hi?", deadline=deadline)
    assert agent.requests[-1].deadline == deadline


@pytest.mark.anyio
async def test_a_text_ask_with_no_deadline_stays_unbounded() -> None:
    """A reply that set no bound (not interactive) keeps the engine's own default."""
    agent = FakeAgent({"converse.reply": "hello"}, clock=_clock)
    await Asks(agent, clock=_clock).text("converse.reply", "Reply.", "hi?")
    assert agent.requests[-1].deadline is None


# ------------------------------------------------------------------- usage atoms (§8, #1530)


class _Failing:
    """An agent whose ask fails with one prepared error, to see what the profiler records."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    @property
    def name(self) -> str:
        return "failing"

    async def ask(self, request: AskRequest) -> AskAnswer:
        raise self._error


def _profiled(agent: Agent) -> tuple[Asks, RecordingProfiler]:
    """The Core's asks over ``agent``, with a recording profiler as the usage sink."""
    profiler = RecordingProfiler()
    return Asks(agent, clock=_clock, profiling=ProfilingWiring(profiler=profiler)), profiler


@pytest.mark.anyio
async def test_a_pre_egress_refusal_records_no_atom() -> None:
    """§6 rule 7: nothing left the process, so there is no call to record — not even unknown.

    Every refusal that never reaches an engine says so itself (``InferenceError.calls == 0``):
    a trust refusal, an unusable attachment, an unverifiable ceiling. Recording such a call as
    one unknown atom would invent both a call and, after the one permitted reduction retry, a
    second one for the same work.
    """
    unsent_attachment = AttachmentError("unreadable")
    unsent_attachment.calls = 0  # what an adapter sets when the request never reached the engine
    for error in (
        NotClearedError("refused", engine="refusing", level="cloud"),
        unsent_attachment,
        UnverifiableBudgetError("no ceiling"),
    ):
        asks, profiler = _profiled(_Failing(error))
        with pytest.raises(type(error)):
            await asks.text("converse.reply", "Reply.", "hi?")
        assert profiler.usage == [], error


@pytest.mark.anyio
async def test_a_failure_after_egress_is_unknown_not_a_free_call() -> None:
    """The request went out: the call happened and nobody reported its tokens (§6 rule 5)."""
    asks, profiler = _profiled(_Failing(RuntimeError("connection reset")))
    with pytest.raises(RuntimeError):
        await asks.text("converse.reply", "Reply.", "hi?")
    assert len(profiler.usage) == 1
    (atom,) = profiler.usage
    assert atom.calls == 1
    assert atom.status is UsageStatus.UNKNOWN
    assert atom.input_tokens is None
    assert atom.output_tokens is None


class _Aggregate:
    """An agent whose answer carries whatever usage and model it is given, for the atom's shape."""

    def __init__(self, usage: Usage, model: str | None = None) -> None:
        self._usage = usage
        self._model = model

    @property
    def name(self) -> str:
        return "aggregate"

    async def ask(self, request: AskRequest) -> AskAnswer:
        return AskAnswer(
            text="ok",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="aggregate", model=self._model, at=_clock()),
            usage=self._usage,
        )


@pytest.mark.anyio
async def test_an_aggregate_that_reports_nothing_records_no_zero() -> None:
    """PR #1667 F8: an unreported aggregate is unknown, never "spent nothing" (#1530 §8.3).

    ``AskAnswer.usage`` defaults to zero, so an adapter that reported nothing looks exactly like
    one that reported zero. The atom's status already said unknown; its numbers must not say 0.
    """
    asks, profiler = _profiled(_Aggregate(Usage()))
    await asks.text("converse.reply", "Reply.", "hi?")
    (atom,) = profiler.usage
    assert atom.status is UsageStatus.UNKNOWN
    assert atom.calls == 1
    assert (atom.input_tokens, atom.output_tokens) == (None, None)
    assert (atom.cache_read_tokens, atom.cache_write_tokens) == (None, None)
    assert atom.cost_usd is None


@pytest.mark.anyio
async def test_a_reported_aggregate_keeps_its_numbers() -> None:
    asks, profiler = _profiled(
        _Aggregate(Usage(input_tokens=11, output_tokens=3, cost_usd=0.25, cost_known=True))
    )
    await asks.text("converse.reply", "Reply.", "hi?")
    (atom,) = profiler.usage
    assert atom.status is UsageStatus.REPORTED
    assert (atom.input_tokens, atom.output_tokens) == (11, 3)


@pytest.mark.anyio
async def test_an_aggregate_names_the_model_the_adapter_says_answered() -> None:
    """#1840: the atom carries the answering model, so a spend says who spent it.

    ``answer.provenance.model`` is the adapter's own identity for the model that replied; the
    record layer hashes it, exactly as it hashes a provider's label.
    """
    asks, profiler = _profiled(_Aggregate(Usage(input_tokens=5), model="a-real-model-name"))
    await asks.text("converse.reply", "Reply.", "hi?")
    (atom,) = profiler.usage
    assert atom.model_label == "a-real-model-name"


@pytest.mark.anyio
@pytest.mark.parametrize("model", [None, ""])
async def test_an_aggregate_that_names_no_model_records_no_label(model: str | None) -> None:
    """#1840: unknown stays ``None``, from a missing model and from a blank one alike.

    A slot whose model is unset may report ``""``, and recording that would claim a model exists
    with no name — so the call site normalises it, not only the record layer's ``hashed_label``.
    """
    asks, profiler = _profiled(_Aggregate(Usage(input_tokens=5), model=model))
    await asks.text("converse.reply", "Reply.", "hi?")
    (atom,) = profiler.usage
    assert atom.model_label is None


@pytest.mark.anyio
async def test_a_closed_choice_returns_the_option_the_answer_names() -> None:
    """#154: a System-1 ask answers one option, under a preamble that asks for that, not JSON."""
    agent = FakeAgent({"command.exit_check": "keep_day"}, clock=_clock)
    asks = Asks(agent, clock=_clock)
    chosen, answer = await asks.options(
        "command.exit_check",
        "Choose.",
        "Which?",
        OptionsShape(("keep_hour", "keep_day", "unsure"), abstain="unsure"),
    )
    assert chosen == "keep_day"
    assert answer.options is not None
    assert answer.options["keep_day"] > 0
    request = agent.requests[-1]
    assert isinstance(request.shape, OptionsShape)
    assert request.instructions.startswith(CHOICE_PREAMBLE)
    assert "Answer with exactly one of the options" in request.instructions
    assert service_class(request) is ServiceClass.SYSTEM1


@pytest.mark.anyio
async def test_an_abstention_is_none_and_the_task_decides_what_it_means() -> None:
    """#155: the engine declining is not a value; the asking task applies its own rule."""
    agent = FakeAgent({"command.exit_check": "unsure"}, clock=_clock)
    asks = Asks(agent, clock=_clock)
    chosen, answer = await asks.options(
        "command.exit_check",
        "Choose.",
        "Which?",
        OptionsShape(("keep_hour", "keep_day", "unsure"), abstain="unsure"),
    )
    assert chosen is None
    assert answer.abstained is True


@pytest.mark.anyio
async def test_a_tie_answers_the_first_option_the_shape_lists() -> None:
    agent = FakeAgent(
        {"command.exit_check": {"keep_hour": 1.0, "keep_day": 1.0}},
        clock=_clock,
    )
    chosen, _ = await Asks(agent, clock=_clock).options(
        "command.exit_check",
        "Choose.",
        "Which?",
        OptionsShape(("keep_hour", "keep_day")),
    )
    assert chosen == "keep_hour"


@pytest.mark.anyio
async def test_a_closed_choice_carries_the_deadline_the_task_set() -> None:
    agent = FakeAgent({"command.exit_check": "keep_hour"}, clock=_clock)
    deadline = NOW.replace(hour=9)
    await Asks(agent, clock=_clock).options(
        "command.exit_check",
        "Choose.",
        "Which?",
        OptionsShape(("keep_hour", "let_go")),
        deadline=deadline,
    )
    assert agent.requests[-1].deadline == deadline
