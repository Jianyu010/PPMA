"""Tests for prompt rendering and answer parsing in ``ppma.hyper_agent.adapters.agents._render``."""

import asyncio
import json
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents._render import (
    PICTURE_INSTRUCTION,
    RawAnswer,
    ReAsk,
    add_usage,
    answer_with_reask,
    extract_json,
    match_option,
    parse_shape,
    reask_text,
    render_body,
    render_prompt,
    shape_instruction,
)
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskRequest,
    Attachment,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    TextShape,
    ToolSpec,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
TEXT = TextShape()
SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"enum": ["digest", "noise"]}, "reason": {"type": "string"}},
    "required": ["verdict"],
}


def _request(shape: TextShape | JsonShape | OptionsShape = TEXT, **overrides: object) -> AskRequest:
    fields: dict[str, object] = {
        "task": "ingest.gate",
        "instructions": "You are part of PPMA.",
        "question": "Is this worth digesting?",
        "shape": shape,
        "context": (
            ContextBlock("NOW", '"2026-10-16T08:00:00Z"'),
            ContextBlock("EVENT", '{"type": "diet.meal_logged"}'),
            ContextBlock("GUIDE", "Plain guide text.\n", media_type="text/plain"),
        ),
    }
    fields.update(overrides)
    return AskRequest(**fields)  # type: ignore[arg-type]


def _provenance() -> ModelProvenance:
    return ModelProvenance(adapter="stub", model="m", at=FIXED_TIME)


# ---------------------------------------------------------------- rendering


def test_render_prompt_orders_sections() -> None:
    prompt = render_prompt(_request())
    assert prompt.startswith("You are part of PPMA.\n\n### NOW\n")
    positions = [prompt.index(f"### {label}") for label in ("NOW", "EVENT", "GUIDE", "QUESTION")]
    assert positions == sorted(positions)
    assert "### GUIDE\nPlain guide text." in prompt
    assert prompt.endswith("### QUESTION\nIs this worth digesting?\n\nAnswer in plain text.")


def test_render_body_excludes_instructions() -> None:
    body = render_body(_request())
    assert "You are part of PPMA." not in body
    assert body.startswith("### NOW\n")


def test_shape_instruction_per_shape() -> None:
    assert shape_instruction(_request()) == "Answer in plain text."
    json_text = shape_instruction(_request(JsonShape(SCHEMA)))
    assert json_text.startswith("Answer with JSON matching this schema, and nothing else:\n")
    assert json.loads(json_text.split("\n", 1)[1]) == SCHEMA
    assert shape_instruction(_request(OptionsShape(("attend", "ignore")))) == (
        'Answer with exactly one of these options, and nothing else: "attend", "ignore"'
    )


def test_shape_in_instructions_closes_the_body_with_a_pointer() -> None:
    """#1009: when the caller put the schema in the instructions, the body ends with a short
    pointer to it, not the schema itself."""
    body = render_body(_request(JsonShape(SCHEMA), shape_in_instructions=True))
    assert body.endswith(
        "### QUESTION\nIs this worth digesting?\n\n"
        "Answer with JSON matching the schema in the instructions, and nothing else."
    )
    schema_text = shape_instruction(_request(JsonShape(SCHEMA)))
    assert schema_text not in body
    # Without the flag, and for a non-JSON shape with it, the close is byte for byte as before.
    assert render_body(_request(JsonShape(SCHEMA))).endswith(schema_text)
    assert render_body(_request(shape_in_instructions=True)).endswith("Answer in plain text.")
    assert render_body(
        _request(OptionsShape(("attend", "ignore")), shape_in_instructions=True)
    ).endswith('Answer with exactly one of these options, and nothing else: "attend", "ignore"')


def test_render_attachments_text_inline_binary_described() -> None:
    request = _request(
        attachments=(
            Attachment("note.txt", "text/plain", data=b"hello\n"),
            Attachment("scan.png", "image/png", data=b"\x89PNG"),
            Attachment("doc.pdf", "application/pdf", uri="file:///tmp/doc.pdf"),
        )
    )
    body = render_body(request)
    assert "### ATTACHMENTS\n" in body
    assert "- note.txt (text/plain):\n```\nhello\n```" in body
    assert "- scan.png (image/png), 4 bytes: binary, not readable by this agent" in body
    assert "- doc.pdf (application/pdf): file:///tmp/doc.pdf" in body
    with_files = render_body(request, files={1: "/work/1-scan.png"})
    assert "- scan.png (image/png), 4 bytes: read the file at /work/1-scan.png" in with_files


def test_render_tools_as_json() -> None:
    tool = ToolSpec("mail.send", "Send a mail", {"type": "object"})
    body = render_body(_request(tools=(tool,)))
    section = body.split("### TOOLS\n", 1)[1].split("\n\n", 1)[0]
    assert json.loads(section) == [
        {"name": "mail.send", "description": "Send a mail", "schema": {"type": "object"}}
    ]


def test_no_attachments_or_tools_sections_when_empty() -> None:
    body = render_body(_request())
    assert "### ATTACHMENTS" not in body
    assert "### TOOLS" not in body


def test_reask_text_is_the_prompts_doc_wording() -> None:
    assert reask_text("$.verdict: bad") == (
        "Your previous answer did not match the required shape: $.verdict: bad. "
        "Answer again with JSON in exactly the requested shape."
    )


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    "raw",
    [
        '{"verdict": "digest"}',
        '```json\n{"verdict": "digest"}\n```',
        'Sure, here it is:\n```\n{"verdict": "digest"}\n```\nDone.',
        'The answer is {"verdict": "digest"} as requested.',
        '  {"verdict": "digest"}  ',
    ],
)
def test_extract_json_tolerates_fences_and_prose(raw: str) -> None:
    assert extract_json(raw) == {"verdict": "digest"}


def test_extract_json_finds_arrays_and_rejects_prose() -> None:
    assert extract_json("items: [1, 2]") == [1, 2]
    with pytest.raises(ValueError, match="no JSON value"):
        extract_json("no json here")


@pytest.mark.parametrize(
    "raw", [" Attend ", "ATTEND", "'attend'", '"attend"', "`attend`.", "attend."]
)
def test_match_option_normalises(raw: str) -> None:
    assert match_option(raw, ("attend", "ignore")) == "attend"


def test_match_option_rejects_ambiguous_and_unknown() -> None:
    assert match_option("A", ("a", "A")) is None
    assert match_option("other", ("attend", "ignore")) is None


def test_parse_text_shape_keeps_text() -> None:
    assert parse_shape(_request(), "  free text ").text == "  free text "


def test_parse_json_shape_validates() -> None:
    parsed = parse_shape(_request(JsonShape(SCHEMA)), '{"verdict": "noise"}')
    assert parsed.json == {"verdict": "noise"}
    with pytest.raises(AnswerShapeError, match=r"\$\.verdict: 'maybe' is not one of"):
        parse_shape(_request(JsonShape(SCHEMA)), '{"verdict": "maybe"}')
    with pytest.raises(AnswerShapeError, match=r"\$: no JSON value"):
        parse_shape(_request(JsonShape(SCHEMA)), "nothing")


def test_parse_json_shape_prefers_structured_output() -> None:
    parsed = parse_shape(_request(JsonShape(SCHEMA)), "ignored", structured={"verdict": "noise"})
    assert parsed.json == {"verdict": "noise"}
    with pytest.raises(AnswerShapeError):
        parse_shape(_request(JsonShape(SCHEMA)), '{"verdict": "noise"}', structured={"x": 1})


@pytest.mark.parametrize(
    "raw", ["ignore", '"ignore"', '{"value": "Ignore"}', '{"answer": "ignore"}']
)
def test_parse_options_shape_matches_one_option(raw: str) -> None:
    parsed = parse_shape(_request(OptionsShape(("attend", "ignore"))), raw)
    assert parsed.options == {"attend": 0.0, "ignore": 1.0}


def test_parse_options_shape_rejects_other_text() -> None:
    with pytest.raises(AnswerShapeError, match="exactly one of"):
        parse_shape(_request(OptionsShape(("attend", "ignore"))), "maybe later")


def test_parse_options_shape_keeps_the_option_the_engine_named() -> None:
    """#155: the choice survives the parse, so an abstention can be told from a decision."""
    parsed = parse_shape(
        _request(OptionsShape(("attend", "ignore", "unsure"), abstain="unsure")), "unsure"
    )
    assert parsed.chosen == "unsure"
    assert parsed.options == {"attend": 0.0, "ignore": 0.0, "unsure": 1.0}


# ---------------------------------------------------------------- re-ask loop


def test_add_usage_sums() -> None:
    total = add_usage(Usage(1, 2, 0.5), Usage(10, 20, 0.25))
    assert (total.input_tokens, total.output_tokens, total.cost_usd) == (11, 22, 0.75)


def test_add_usage_keeps_cache_counts_only_when_every_attempt_reports_them() -> None:
    # #776: a re-ask whose second call did not report the cache leaves the total unknown.
    first = Usage(10, cache_read_tokens=8, cache_write_tokens=0)
    total = add_usage(first, Usage(12, cache_read_tokens=9, cache_write_tokens=3))
    assert (total.cache_read_tokens, total.cache_write_tokens) == (17, 3)
    unknown = add_usage(first, Usage(12))
    assert (unknown.cache_read_tokens, unknown.cache_write_tokens) == (None, None)


def test_add_usage_preserves_observed_zero_only_when_all_attempts_known() -> None:
    reported_zero = Usage(cost_usd=0.0, cost_known=True)
    reported_charge = Usage(cost_usd=0.02, cost_known=True)
    missing = Usage(cost_usd=0.0)

    fully_reported = add_usage(reported_zero, reported_charge)
    assert fully_reported.cost_usd == 0.02
    assert fully_reported.cost_known

    partly_unreported = add_usage(reported_charge, missing)
    assert partly_unreported.cost_usd == 0.02
    assert not partly_unreported.cost_known
    assert not add_usage(missing, reported_zero).cost_known


def test_answer_with_reask_first_answer_good() -> None:
    calls: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        calls.append(reask)
        return RawAnswer('{"verdict": "digest"}', Usage(5, 1, 0.01), _provenance())

    answer = asyncio.run(answer_with_reask(_request(JsonShape(SCHEMA)), call))
    assert calls == [None]
    assert answer.json == {"verdict": "digest"}
    assert answer.calls == 1
    assert answer.calibrated is False
    assert answer.usage == Usage(5, 1, 0.01)


def test_answer_with_reask_retries_once_and_sums_usage() -> None:
    calls: list[ReAsk | None] = []
    second = ModelProvenance(adapter="stub", model="m", at=FIXED_TIME, request_id="second")

    async def call(reask: ReAsk | None) -> RawAnswer:
        calls.append(reask)
        if reask is None:
            return RawAnswer('{"verdict": "maybe"}', Usage(5, 1, 0.01), _provenance())
        return RawAnswer('{"verdict": "noise"}', Usage(7, 2, 0.02), second)

    answer = asyncio.run(answer_with_reask(_request(JsonShape(SCHEMA)), call))
    assert len(calls) == 2
    reask = calls[1]
    assert reask is not None
    assert reask.previous == '{"verdict": "maybe"}'
    assert reask.text.startswith("Your previous answer did not match the required shape: $.verdict")
    assert answer.json == {"verdict": "noise"}
    assert answer.calls == 2
    assert answer.usage == Usage(12, 3, 0.03)
    assert answer.provenance.request_id == "second"


def test_answer_with_reask_gives_up_after_two_failures() -> None:
    async def call(reask: ReAsk | None) -> RawAnswer:
        return RawAnswer("not json", Usage(), _provenance())

    with pytest.raises(AnswerShapeError, match=r"task=ingest\.gate: answer broke its shape twice"):
        asyncio.run(answer_with_reask(_request(JsonShape(SCHEMA)), call))


def test_a_readable_picture_comes_with_the_generic_picture_instruction() -> None:
    """#370: a picture the agent can open or see is not just named; the agent is asked what is
    in it, in words that know no domain (ADR-0028)."""
    request = _request(attachments=(Attachment("lunch.jpg", "image/jpeg", data=b"\xff\xd8"),))
    with_file = render_body(request, files={0: "/work/0-lunch.jpg"})
    assert PICTURE_INSTRUCTION in with_file
    assert "what is in" in PICTURE_INSTRUCTION
    shown = render_body(request, shown=frozenset({0}))
    assert "- lunch.jpg (image/jpeg), 2 bytes: shown with this message" in shown
    assert PICTURE_INSTRUCTION in shown


def test_no_picture_instruction_without_a_picture_the_agent_can_see() -> None:
    text_only = _request(attachments=(Attachment("note.txt", "text/plain", data=b"hi"),))
    assert PICTURE_INSTRUCTION not in render_body(text_only)
    unreadable = _request(attachments=(Attachment("scan.png", "image/png", data=b"\x89PNG"),))
    assert PICTURE_INSTRUCTION not in render_body(unreadable)
    pdf = _request(attachments=(Attachment("doc.pdf", "application/pdf", data=b"%PDF"),))
    assert PICTURE_INSTRUCTION not in render_body(pdf, files={0: "/work/0-doc.pdf"})


def test_history_is_joined_between_the_instructions_and_the_body() -> None:
    """#913: an agent that takes one prompt gets the history in order, verbatim."""
    request = AskRequest(
        task="mission.run",
        instructions="Frame.",
        question="Go?",
        shape=TEXT,
        context=(ContextBlock("NOW", '"t"'),),
    )
    plain = render_prompt(request)
    assert plain == f"Frame.\n\n{render_body(request)}"
    with_history = render_prompt(
        AskRequest(
            task=request.task,
            instructions=request.instructions,
            question=request.question,
            shape=request.shape,
            context=request.context,
            history=(HistoryMessage("user", "base\n"), HistoryMessage("assistant", "report")),
        )
    )
    assert with_history == (
        "Frame.\n\n### HISTORY 1 (user)\nbase\n\n\n### HISTORY 2 (assistant)\nreport\n\n"
        + render_body(request)
    )


@pytest.mark.parametrize(
    "raw", ["", "   ", "\t\r\n", "\u2003", "\u200b", "\ufeff", "\u200c\u200d", "\u200b \ufeff"]
)
def test_parse_text_shape_rejects_blank_without_trimming_content(raw: str) -> None:
    with pytest.raises(AnswerShapeError, match="text answer is empty or whitespace"):
        parse_shape(_request(TextShape()), raw)
    assert parse_shape(_request(TextShape()), "  actual answer  ").text == "  actual answer  "


def test_empty_text_reasks_once_in_plain_text_and_counts_usage() -> None:
    calls: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        calls.append(reask)
        if reask is None:
            return RawAnswer(" \n", Usage(3, 1), _provenance())
        return RawAnswer("Answer. ", Usage(5, 2), _provenance())

    answer = asyncio.run(answer_with_reask(_request(TextShape()), call))
    assert answer.text == "Answer. "
    assert answer.calls == 2
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (8, 3)
    assert len(calls) == 2
    assert calls[1] is not None
    assert calls[1].previous == " \n"
    assert "non-empty plain text" in calls[1].text
    assert "JSON" not in calls[1].text


def test_text_shape_repeated_blank_fails_after_exactly_two_calls() -> None:
    attempts: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        attempts.append(reask)
        return RawAnswer("  ", Usage(2, 1), _provenance())

    with pytest.raises(AnswerShapeError, match="answer broke its shape twice") as info:
        asyncio.run(answer_with_reask(_request(TextShape()), call))
    assert info.value.calls == 2
    assert len(attempts) == 2


@pytest.mark.parametrize("structured", [None, [1]])
def test_json_items_false_rejected_through_shape_parser(structured: object) -> None:
    request = _request(JsonShape({"type": "array", "items": False}))
    with pytest.raises(AnswerShapeError, match=r"\$\[0\]: unexpected extra item"):
        parse_shape(request, "[1]", structured=structured)
    assert parse_shape(request, "[]").json == []


def test_invalid_options_shape_reasks_in_options_not_json() -> None:
    calls: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        calls.append(reask)
        return RawAnswer("unknown" if reask is None else "ignore", Usage(), _provenance())

    answer = asyncio.run(answer_with_reask(_request(OptionsShape(("attend", "ignore"))), call))
    assert answer.options == {"attend": 0.0, "ignore": 1.0}
    assert answer.calls == 2
    assert len(calls) == 2
    assert calls[1] is not None
    assert "exactly one of the listed options" in calls[1].text
    assert "JSON" not in calls[1].text


def test_an_abstention_is_reported_and_an_ordinary_choice_is_not() -> None:
    """#155: the answer says the engine declined, on the first call and after a re-ask alike."""

    def answer(raw: str) -> bool:
        async def call(reask: ReAsk | None) -> RawAnswer:
            return RawAnswer(raw, Usage(), _provenance())

        shape = OptionsShape(("attend", "ignore", "unsure"), abstain="unsure")
        return asyncio.run(answer_with_reask(_request(shape), call)).abstained

    assert answer("unsure") is True
    assert answer("ignore") is False


def test_the_answer_carries_the_measured_latency() -> None:
    """#155: latency is provenance, measured around the engine call, not guessed."""

    async def call(reask: ReAsk | None) -> RawAnswer:
        return RawAnswer("ok", Usage(), _provenance())

    answer = asyncio.run(answer_with_reask(_request(TextShape()), call))
    assert answer.provenance.latency_ms is not None
    assert answer.provenance.latency_ms >= 0.0
