"""Tests for ``OpenAIAgent`` in ``ppma.hyper_agent.adapters.agents.openai_compat``.

Every test injects a fake ``post`` transport into the existing ``LLMClient``; no socket opens.

The §20 case this file carries by name: B11 (the wall bound runs from the request's entry to the
end of its reply, so the shape repair a shape failure buys inherits what the first call left of
it and never starts a fresh one, and a second ask gets its own bound rather than the previous
one's leftover).
"""

import asyncio
import email.message
import urllib.error
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._render import PICTURE_INSTRUCTION
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, LLMTransientError
from ppma.hyper_agent.adapters.agents.openai_compat import IMAGE_BUDGET, OpenAIAgent
from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    AnswerShapeError,
    AskBudget,
    AskRequest,
    Attachment,
    AttachmentError,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    OptionsShape,
    PermanentInferenceError,
    Role,
    TextShape,
    Usage,
    is_transient,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"enum": ["digest", "noise"]}},
    "required": ["verdict"],
}


JSON_SHAPE = JsonShape(SCHEMA)
DEFAULT_BUDGET = AskBudget()


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _response(content: str, *, request_id: str = "req-1") -> dict[str, Any]:
    return {
        "id": request_id,
        "model": "test-model",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5},
    }


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://x", code, "boom", email.message.Message(), None)


class FakeTransport:
    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self.calls.append((url, headers, body, timeout))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _agent(
    transport: FakeTransport, *, clock: Callable[[], datetime] = _fixed_clock
) -> OpenAIAgent:
    client = LLMClient(base_url="http://127.0.0.1:18081/v1", model="test-model", post=transport)
    return OpenAIAgent(client, clock=clock)


def _clock_after_each_send(transport: FakeTransport, *, seconds: float) -> Callable[[], datetime]:
    """A clock that moves only while a call is in flight: it counts the POSTs already sent.

    A real engine burns the bound while it thinks, so the second (repair) call of one ask must
    see a later clock than the first; tying the clock to the transport rather than to a number of
    reads keeps the test independent of how often the adapter samples the time.
    """

    def clock() -> datetime:
        return FIXED_TIME + timedelta(seconds=seconds * len(transport.calls))

    return clock


def _request(
    shape: TextShape | JsonShape | OptionsShape = JSON_SHAPE,
    budget: AskBudget = DEFAULT_BUDGET,
    attachments: tuple[Attachment, ...] = (),
) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="Preamble.",
        question="Digest?",
        shape=shape,
        context=(ContextBlock("NOW", '"2026-10-16T08:00:00Z"'),),
        attachments=attachments,
        budget=budget,
    )


def test_data_uri_attachments_are_resolved_before_the_body_is_rendered() -> None:
    transport = FakeTransport([_response("ok")])
    agent = _agent(transport)
    request = _request(
        TextShape(),
        attachments=(
            Attachment("note.txt", "", uri="data:text/plain,hi%20there"),
            Attachment("scan.png", "image/png", uri="data:image/png;base64,iVBORw0KGgo="),
        ),
    )
    assert asyncio.run(agent.ask(request)).text == "ok"
    (_url, _headers, body, _timeout) = transport.calls[0]
    text_part, image_part = body["messages"][1]["content"]
    content = text_part["text"]
    assert "- note.txt (text/plain):\n```\nhi there\n```" in content
    assert "- scan.png (image/png), 8 bytes: shown with this message" in content
    assert "data:" not in content
    assert image_part == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
    }


@pytest.mark.parametrize(
    "attachments",
    [
        (Attachment("receipt.pdf", "application/pdf", data=b"%PDF-1.4"),),
        (Attachment("receipt.pdf", "application/pdf", uri="file:///tmp/receipt.pdf"),),
        (
            Attachment("meal.jpg", "image/jpeg", data=b"\xff\xd8"),
            Attachment("receipt.pdf", "application/pdf", data=b"%PDF-1.4"),
        ),
        (Attachment("receipt.pdf", "", uri="data:application/pdf;base64,JVBERi0xLjQ="),),
        (Attachment("RECEIPT.PDF", "", uri="file:///tmp/receipt"),),
        (Attachment("scan", "application/octet-stream", data=b"%PDF-1.7\ncontents"),),
        (Attachment("scan", "", uri="data:;base64,JVBERi0xLjQ="),),
        (Attachment("scan", "application/octet-stream", data=b"\xef\xbb\xbf%PDF-1.4"),),
    ],
    ids=[
        "inline-pdf",
        "referenced-pdf",
        "image-plus-pdf",
        "pdf-data-uri",
        "upper-case-filename",
        "octet-stream-pdf-magic",
        "typeless-data-uri-pdf-magic",
        "pdf-magic-with-bom",
    ],
)
def test_pdf_requires_pdf_capable_engine_and_never_sends_partial_request(
    attachments: tuple[Attachment, ...],
) -> None:
    transport = FakeTransport([_response("should-not-be-used")])
    with pytest.raises(AttachmentError, match="PDF") as info:
        asyncio.run(_agent(transport).ask(_request(TextShape(), attachments=attachments)))
    assert info.value.calls == 0, "preflight refusal spends no physical model requests"
    assert transport.calls == [], "never send an image while silently dropping its PDF"


def test_extracted_text_with_pdf_filename_is_not_rejected() -> None:
    """#293 F3: file names are not proof that already-extracted text is a PDF."""
    transport = FakeTransport([_response("ok")])
    request = _request(
        TextShape(),
        attachments=(Attachment("invoice.pdf", "text/plain", data=b"line items"),),
    )
    assert asyncio.run(_agent(transport).ask(request)).text == "ok"
    assert len(transport.calls) == 1
    content = transport.calls[0][2]["messages"][1]["content"]
    assert isinstance(content, str)
    assert "line items" in content


def test_pictures_are_sent_as_image_parts_with_the_picture_instruction() -> None:
    """#370: a chat model sees an attached picture, and is asked what is in it."""
    transport = FakeTransport([_response("ok")])
    request = _request(
        TextShape(), attachments=(Attachment("lunch.jpg", "image/jpeg", data=b"\xff\xd8"),)
    )
    asyncio.run(_agent(transport).ask(request))
    (_url, _headers, body, _timeout) = transport.calls[0]
    text_part, image_part = body["messages"][1]["content"]
    assert text_part["type"] == "text"
    assert PICTURE_INSTRUCTION in text_part["text"]
    assert image_part["image_url"]["url"] == "data:image/jpeg;base64,/9g="


def test_a_message_with_no_picture_stays_plain_text() -> None:
    transport = FakeTransport([_response("ok")])
    request = _request(TextShape(), attachments=(Attachment("n.txt", "text/plain", data=b"hi"),))
    asyncio.run(_agent(transport).ask(request))
    assert isinstance(transport.calls[0][2]["messages"][1]["content"], str)


def test_malformed_data_uri_is_permanent_and_makes_no_call() -> None:
    transport = FakeTransport([_response("never")])
    request = _request(
        TextShape(), attachments=(Attachment("scan.png", "image/png", uri="data:image/png"),)
    )
    with pytest.raises(PermanentInferenceError, match=r"scan\.png"):
        asyncio.run(_agent(transport).ask(request))
    assert transport.calls == []


def test_json_shape_uses_json_mode_and_splits_system_from_body() -> None:
    transport = FakeTransport([_response('{"verdict": "digest"}')])
    agent = _agent(transport)
    answer = asyncio.run(agent.ask(_request(budget=AskBudget(max_seconds=7.0, max_tokens=50))))
    assert answer.json == {"verdict": "digest"}
    assert answer.calls == 1
    assert answer.calibrated is False
    assert answer.usage == Usage(input_tokens=3, output_tokens=5)
    assert answer.provenance.adapter == "openai"
    assert answer.provenance.model == "test-model"
    assert answer.provenance.request_id == "req-1"
    assert answer.provenance.at == FIXED_TIME
    assert agent.name == "openai"
    (_url, _headers, body, timeout) = transport.calls[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 50
    assert timeout == 7.0
    assert body["messages"][0] == {"role": "system", "content": "Preamble."}
    user = body["messages"][1]
    assert user["role"] == "user"
    assert user["content"].startswith("### NOW\n")
    assert "Preamble." not in user["content"]
    assert "Answer with JSON matching this schema" in user["content"]


def test_an_unset_wall_bound_is_the_default_even_for_a_direct_ask() -> None:
    """#564 F8: the transport timeout is not the only bound an ask without a policy gets."""
    transport = FakeTransport([_response("ok")])
    asyncio.run(_agent(transport).ask(_request(TextShape())))
    assert transport.calls[0][3] == DEFAULT_ASK_SECONDS

    transport = FakeTransport([_response("ok")])
    request = replace(_request(TextShape()), deadline=FIXED_TIME + timedelta(seconds=5))
    asyncio.run(_agent(transport).ask(request))
    assert transport.calls[0][3] == 5.0


def test_shape_failure_is_reasked_once_with_the_previous_answer() -> None:
    transport = FakeTransport(
        [_response('{"verdict": "maybe"}'), _response('{"verdict": "noise"}', request_id="r2")]
    )
    answer = asyncio.run(_agent(transport).ask(_request()))
    assert answer.json == {"verdict": "noise"}
    assert answer.calls == 2
    assert answer.usage == Usage(input_tokens=6, output_tokens=10)
    assert answer.provenance.request_id == "r2"
    messages = transport.calls[1][2]["messages"]
    assert messages[2] == {"role": "assistant", "content": '{"verdict": "maybe"}'}
    assert messages[3]["role"] == "user"
    assert messages[3]["content"].startswith(
        "Your previous answer did not match the required shape: $.verdict"
    )


def test_second_shape_failure_is_permanent() -> None:
    transport = FakeTransport([_response("nope"), _response("still nope")])
    with pytest.raises(AnswerShapeError, match="twice"):
        asyncio.run(_agent(transport).ask(_request()))
    assert len(transport.calls) == 2


def test_text_and_options_shapes_are_plain_completions() -> None:
    transport = FakeTransport([_response("hello"), _response("'ignore'")])
    agent = _agent(transport)
    assert asyncio.run(agent.ask(_request(TextShape()))).text == "hello"
    assert "response_format" not in transport.calls[0][2]
    options = asyncio.run(agent.ask(_request(OptionsShape(("attend", "ignore"))))).options
    assert options == {"attend": 0.0, "ignore": 1.0}
    assert "response_format" not in transport.calls[1][2]


@pytest.mark.parametrize("code", [429, 503])
def test_transient_transport_failure_passes_through(code: int) -> None:
    transport = FakeTransport([_http_error(code), _http_error(code)])
    with pytest.raises(LLMTransientError) as info:
        asyncio.run(_agent(transport).ask(_request()))
    assert is_transient(info.value)


def test_other_llm_errors_are_permanent() -> None:
    transport = FakeTransport([_http_error(400)])
    with pytest.raises(PermanentInferenceError, match="HTTP 400") as info:
        asyncio.run(_agent(transport).ask(_request()))
    assert not is_transient(info.value)
    empty = FakeTransport([{"choices": []}])
    with pytest.raises(PermanentInferenceError, match="no choices"):
        asyncio.run(_agent(empty).ask(_request()))


def test_inline_attachment_text_is_kept_within_one_budget() -> None:
    from ppma.hyper_agent.adapters.agents.openai_compat import TEXT_BUDGET, _within_text_budget

    big = b"x" * (TEXT_BUDGET - 10)
    request = _request(
        attachments=(
            Attachment("a.json", "application/json", data=big),
            Attachment("b.json", "application/json", data=b'{"too": "much"}' * 10),
            Attachment("c.png", "image/png", data=b"\x89PNG"),
        )
    )
    kept = _within_text_budget(request).attachments
    assert kept[0].data == big
    assert kept[1].data is not None
    assert b"not shown" in kept[1].data
    assert kept[2].data == b"\x89PNG", "binaries are not text: the budget leaves them alone"


def test_only_formats_a_chat_endpoint_accepts_are_sent_as_image_parts() -> None:
    """#372 review: HEIC (an imported phone photo) is not an accepted image input; it is
    described, not sent, so the ask is not rejected."""
    transport = FakeTransport([_response("ok")])
    request = _request(
        TextShape(), attachments=(Attachment("img.heic", "image/heic", data=b"\x00\x00heic"),)
    )
    asyncio.run(_agent(transport).ask(request))
    content = transport.calls[0][2]["messages"][1]["content"]
    assert isinstance(content, str)
    assert "- img.heic (image/heic), 6 bytes: binary, not readable by this agent" in content
    assert PICTURE_INSTRUCTION not in content


def test_pictures_past_the_image_budget_are_described_not_sent() -> None:
    """#372 review: like text, images have one per-ask byte budget; a picture past it is
    described, so an oversized body does not fail the whole ask."""
    transport = FakeTransport([_response("ok")])
    big = b"\xff\xd8" + b"x" * IMAGE_BUDGET
    request = _request(
        TextShape(),
        attachments=(
            Attachment("small.jpg", "image/jpeg", data=b"\xff\xd8"),
            Attachment("big.jpg", "image/jpeg", data=big),
        ),
    )
    asyncio.run(_agent(transport).ask(request))
    text_part, *images = transport.calls[0][2]["messages"][1]["content"]
    assert len(images) == 1
    assert "- small.jpg (image/jpeg), 2 bytes: shown with this message" in text_part["text"]
    assert f"- big.jpg (image/jpeg), {len(big)} bytes: binary, not readable" in text_part["text"]


def test_an_empty_picture_is_described_not_sent() -> None:
    """#372 review: an image part with no bytes is invalid and would fail the whole ask."""
    transport = FakeTransport([_response("ok")])
    request = _request(TextShape(), attachments=(Attachment("e.jpg", "image/jpeg", data=b""),))
    asyncio.run(_agent(transport).ask(request))
    content = transport.calls[0][2]["messages"][1]["content"]
    assert isinstance(content, str)
    assert "- e.jpg (image/jpeg), 0 bytes: binary, not readable by this agent" in content


@pytest.mark.anyio
async def test_absolute_deadline_clamps_transport_timeout() -> None:
    from dataclasses import replace
    from datetime import timedelta

    transport = FakeTransport([_response('{"verdict":"digest"}')])
    request = replace(_request(), deadline=FIXED_TIME + timedelta(seconds=3))
    await _agent(transport).ask(request)
    assert transport.calls[0][3] == 3


@pytest.mark.anyio
async def test_expired_absolute_deadline_never_calls_transport() -> None:
    from dataclasses import replace
    from datetime import timedelta

    transport = FakeTransport([])
    request = replace(_request(), deadline=FIXED_TIME - timedelta(seconds=1))
    with pytest.raises(PermanentInferenceError, match="deadline already passed"):
        await _agent(transport).ask(request)
    assert transport.calls == []


def test_a_shape_repair_gets_only_what_is_left_of_the_deadline() -> None:
    # B11: the repair is a second call inside the same ask, so it inherits the remainder rather
    # than resetting the wall bound the request arrived with.
    transport = FakeTransport(
        [_response('{"verdict": "maybe"}'), _response('{"verdict": "noise"}', request_id="r2")]
    )
    request = replace(_request(), deadline=FIXED_TIME + timedelta(seconds=3))
    answer = asyncio.run(
        _agent(transport, clock=_clock_after_each_send(transport, seconds=1)).ask(request)
    )
    assert answer.json == {"verdict": "noise"}
    assert answer.calls == 2
    assert [sent[3] for sent in transport.calls] == [3, 2], (
        "the repair got what the first call left"
    )


def test_a_repair_that_would_start_past_the_deadline_sends_nothing() -> None:
    # B11: a repair that cannot start inside the bound is refused before its POST, so the owner
    # waits out the bound that was measured at the entry and the engine is not asked again.
    transport = FakeTransport(
        [_response('{"verdict": "maybe"}'), _response('{"verdict": "noise"}', request_id="r2")]
    )
    request = replace(_request(), deadline=FIXED_TIME + timedelta(seconds=3))
    with pytest.raises(PermanentInferenceError, match="deadline already passed") as info:
        asyncio.run(
            _agent(transport, clock=_clock_after_each_send(transport, seconds=4)).ask(request)
        )
    assert len(transport.calls) == 1, "the refused repair never became a POST"
    assert info.value.calls == 1, "the first reply's send is counted; the refused repair is not"


def test_a_second_ask_gets_its_own_bound_rather_than_the_last_ones_leftover() -> None:
    # B11: nothing about one ask's wall clock survives it, so a task that follows a neighbour
    # starts from its own bound instead of the part of the previous one that was left.
    transport = FakeTransport(
        [_response('{"verdict": "digest"}'), _response('{"verdict": "noise"}', request_id="r2")]
    )
    request = replace(_request(), deadline=FIXED_TIME + timedelta(seconds=3))
    agent = _agent(transport)
    assert asyncio.run(agent.ask(request)).json == {"verdict": "digest"}
    assert asyncio.run(agent.ask(request)).json == {"verdict": "noise"}
    assert [sent[3] for sent in transport.calls] == [3, 3]


def _cut(content: str) -> dict[str, Any]:
    response = _response(content)
    response["choices"][0]["finish_reason"] = "length"
    return response


def test_the_ask_budget_reaches_the_endpoint() -> None:
    # #688: per-task output budgets travel as max_tokens and reasoning_effort.
    transport = FakeTransport([_response('{"verdict": "noise"}')])
    budget = AskBudget(max_tokens=3000, effort="low")
    asyncio.run(_agent(transport).ask(_request(budget=budget)))
    body = transport.calls[0][2]
    assert (body["max_tokens"], body["reasoning_effort"]) == (3000, "low")


def test_an_answer_cut_at_the_output_limit_is_reasked_shorter() -> None:
    # A reasoning model that spends its budget thinking returns empty or cut-off content.
    transport = FakeTransport([_cut(""), _response('{"verdict": "noise"}')])
    budget = AskBudget(max_tokens=3000, effort="low")
    answer = asyncio.run(_agent(transport).ask(_request(budget=budget)))
    assert answer.json == {"verdict": "noise"}
    assert answer.calls == 2
    reask = transport.calls[1][2]["messages"][3]["content"]
    assert "cut off at the output limit" in reask
    assert "Think briefly" in reask
    assert transport.calls[1][2]["max_tokens"] == 3000


def test_an_answer_cut_twice_fails_as_a_shape_error_and_is_never_applied() -> None:
    transport = FakeTransport([_cut('{"verdict": "no'), _cut("")])
    with pytest.raises(AnswerShapeError, match="cut off at the output limit"):
        asyncio.run(_agent(transport).ask(_request(budget=AskBudget(max_tokens=10))))
    assert len(transport.calls) == 2


def test_any_answer_stopped_at_the_limit_is_reasked() -> None:
    # PR #770 review F4: an answer stopped at the limit is cut, even when what came parses.
    transport = FakeTransport([_cut('{"verdict": "noise"}'), _response('{"verdict": "digest"}')])
    answer = asyncio.run(_agent(transport).ask(_request(budget=AskBudget(max_tokens=10))))
    assert answer.json == {"verdict": "digest"}
    assert answer.calls == 2


def test_a_partial_text_answer_cut_at_the_limit_is_reasked_in_text_terms() -> None:
    transport = FakeTransport([_cut("Your week looks bu"), _response("Your week looks busy.")])
    answer = asyncio.run(_agent(transport).ask(_request(TextShape())))
    assert answer.text == "Your week looks busy."
    reask = transport.calls[1][2]["messages"][3]["content"]
    assert "answer again, completely and in fewer words" in reask
    assert "JSON" not in reask


def test_an_empty_text_answer_cut_at_the_limit_is_reasked_not_returned() -> None:
    # PR #770 review F3: free text always parses, so an empty cut-off reply must be caught.
    transport = FakeTransport([_cut(""), _response("Here you go.")])
    answer = asyncio.run(_agent(transport).ask(_request(TextShape())))
    assert answer.text == "Here you go."
    assert answer.calls == 2
    assert "cut off at the output limit" in transport.calls[1][2]["messages"][3]["content"]


def test_an_empty_text_answer_cut_twice_fails() -> None:
    transport = FakeTransport([_cut(""), _cut("  ")])
    with pytest.raises(AnswerShapeError, match="cut off at the output limit"):
        asyncio.run(_agent(transport).ask(_request(TextShape())))


@pytest.mark.parametrize("raw", [b"PRIVATE invalid JSON", b"\xff", b"[]", b"null"])
def test_transport_envelope_errors_reach_agent_as_permanent(raw: bytes) -> None:
    """#760: malformed HTTP envelopes must not trigger a transient retry or shape re-ask."""
    import io
    from unittest.mock import Mock, patch

    response = io.BytesIO(raw)
    client = LLMClient(base_url="https://example.invalid/v1", model="test-model")
    agent = OpenAIAgent(client, clock=_fixed_clock)
    open_response = Mock(return_value=response)
    with (
        patch("urllib.request.build_opener", return_value=Mock(open=open_response)),
        pytest.raises(PermanentInferenceError) as info,
    ):
        asyncio.run(agent.ask(_request(TextShape())))
    assert not is_transient(info.value)
    assert open_response.call_count == 1
    assert "PRIVATE" not in str(info.value)
    assert response.closed


def test_oversized_http_response_reaches_agent_as_permanent() -> None:
    """#759: the full adapter boundary stays permanent even for an unbounded peer."""
    import io
    from unittest.mock import Mock, patch

    from ppma.hyper_agent.adapters.agents.llm_client import MAX_RESPONSE_BYTES

    response = io.BytesIO(b'{"x":"' + b"x" * MAX_RESPONSE_BYTES)
    client = LLMClient(base_url="https://example.invalid/v1", model="test-model")
    open_response = Mock(return_value=response)
    with (
        patch("urllib.request.build_opener", return_value=Mock(open=open_response)),
        pytest.raises(PermanentInferenceError, match="exceeds 8 MiB") as info,
    ):
        asyncio.run(OpenAIAgent(client, clock=_fixed_clock).ask(_request(TextShape())))
    assert not is_transient(info.value)
    assert open_response.call_count == 1
    assert response.closed


def test_deeply_nested_http_json_is_permanent_at_agent_boundary() -> None:
    """#760: decoder RecursionError must never escape the adapter or be retried."""
    import io
    from unittest.mock import Mock, patch

    response = io.BytesIO(b"[" * 20_000 + b"]" * 20_000)
    client = LLMClient(base_url="https://example.invalid/v1", model="test-model")
    open_response = Mock(return_value=response)
    with (
        patch("urllib.request.build_opener", return_value=Mock(open=open_response)),
        pytest.raises(PermanentInferenceError, match="invalid JSON or UTF-8") as info,
    ):
        asyncio.run(OpenAIAgent(client, clock=_fixed_clock).ask(_request(TextShape())))
    assert not is_transient(info.value)
    assert open_response.call_count == 1
    assert response.closed


# ---------------------------------------------------------------- history (#913, ADR-0041 point 9)


def test_without_history_the_request_is_one_system_and_one_user_message() -> None:
    transport = FakeTransport([_response('{"verdict": "noise"}')])
    asyncio.run(_agent(transport).ask(_request()))
    messages = transport.calls[0][2]["messages"]
    assert [message["role"] for message in messages] == ["system", "user"]
    assert messages[0]["content"] == "Preamble."
    assert messages[1]["content"].startswith('### NOW\n"2026-10-16T08:00:00Z"\n\n### QUESTION')


def _history_request(*texts: str) -> AskRequest:
    roles: tuple[Role, Role] = ("user", "assistant")
    return replace(
        _request(),
        history=tuple(HistoryMessage(roles[index % 2], text) for index, text in enumerate(texts)),
    )


def test_each_history_message_is_its_own_message_before_the_request() -> None:
    transport = FakeTransport([_response('{"verdict": "noise"}')])
    asyncio.run(_agent(transport).ask(_history_request("base", "report", "delta")))
    messages = transport.calls[0][2]["messages"]
    assert [(m["role"], m["content"]) for m in messages[:4]] == [
        ("system", "Preamble."),
        ("user", "base"),
        ("assistant", "report"),
        ("user", "delta"),
    ]
    assert messages[4]["role"] == "user"
    assert messages[4]["content"].startswith("### NOW")
    assert len(messages) == 5


def test_a_changed_later_message_leaves_the_earlier_ones_byte_identical() -> None:
    transport = FakeTransport(
        [_response('{"verdict": "noise"}'), _response('{"verdict": "noise"}')]
    )
    agent = _agent(transport)
    asyncio.run(agent.ask(_history_request("base", "report", "delta one")))
    asyncio.run(agent.ask(_history_request("base", "report", "delta two", "input")))
    first, second = (call[2]["messages"] for call in transport.calls)
    assert second[:3] == first[:3]
    assert second[3] != first[3]


def test_a_reask_follows_the_history_and_the_request() -> None:
    transport = FakeTransport([_response("not json"), _response('{"verdict": "noise"}')])
    asyncio.run(_agent(transport).ask(_history_request("base")))
    messages = transport.calls[1][2]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "user", "assistant", "user"]
    assert messages[1]["content"] == "base"


@pytest.mark.parametrize("blank", ["", " \t\n", "\u200b", "\ufeff"])
def test_http_text_shape_stopped_blank_gets_one_reask(blank: str) -> None:
    first = _response(blank)
    first["choices"][0]["finish_reason"] = "stop"
    transport = FakeTransport([first, _response("Valid answer")])
    answer = asyncio.run(_agent(transport).ask(_request(TextShape())))
    assert answer.text == "Valid answer"
    assert answer.calls == 2
    assert len(transport.calls) == 2
    repair_prompt = transport.calls[1][2]["messages"][3]["content"]
    assert "non-empty plain text" in repair_prompt
    assert "JSON" not in repair_prompt


def test_http_text_shape_stopped_blank_twice_is_permanent() -> None:
    first = _response("")
    first["choices"][0]["finish_reason"] = "stop"
    second = _response(" \n")
    second["choices"][0]["finish_reason"] = "stop"
    transport = FakeTransport([first, second])
    with pytest.raises(AnswerShapeError, match="answer broke its shape twice") as info:
        asyncio.run(_agent(transport).ask(_request(TextShape())))
    assert not is_transient(info.value)
    assert info.value.calls == 2
    assert len(transport.calls) == 2


def test_explicit_thinking_false_is_forwarded_and_default_does_not_add_a_field() -> None:
    """#857: Qwen-style thinking off is a real HTTP parameter, not a UI-only flag."""
    transport = FakeTransport([_response("off"), _response("default")])
    agent = _agent(transport)
    assert (
        asyncio.run(agent.ask(_request(TextShape(), budget=AskBudget(thinking=False)))).text
        == "off"
    )
    assert transport.calls[0][2]["enable_thinking"] is False
    assert asyncio.run(agent.ask(_request(TextShape()))).text == "default"
    assert "enable_thinking" not in transport.calls[1][2]


def test_budget_field_400_fallback_must_not_remove_explicit_thinking_off() -> None:
    """#857: a budget-field fallback may never silently re-enable reasoning."""
    transport = FakeTransport([_http_error(400), _response("ok")])
    answer = asyncio.run(
        _agent(transport).ask(
            _request(TextShape(), budget=AskBudget(max_tokens=100, thinking=False))
        )
    )
    assert answer.text == "ok"
    assert answer.calls == 2
    assert len(transport.calls) == 2
    assert transport.calls[0][2]["enable_thinking"] is False
    assert transport.calls[1][2]["enable_thinking"] is False
    assert "max_tokens" not in transport.calls[1][2]


def test_unsupported_explicit_thinking_switch_fails_closed() -> None:
    """#857: unsupported providers must never silently ignore an on/off choice."""
    transport = FakeTransport([_http_error(400)])
    with pytest.raises(PermanentInferenceError):
        asyncio.run(_agent(transport).ask(_request(TextShape(), budget=AskBudget(thinking=False))))
    assert len(transport.calls) == 1
