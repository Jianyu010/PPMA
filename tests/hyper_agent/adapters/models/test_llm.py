"""Tests for the OpenAI-compatible LLM model adapter in ``ppma.hyper_agent.adapters.models.llm``.

Every test injects a fake ``post_json`` transport; no socket is ever opened and no key is ever
real.
"""

import asyncio
import email.message
import json
import os
import urllib.error
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.hyper_agent.adapters.models._llm_prompts import framing_for
from ppma.hyper_agent.adapters.models.llm import (
    LLMClient,
    LLMError,
    LLMInference,
    LLMTransientError,
)
from ppma.hyper_agent.ports import ChatMessage, DecideRequest, GenerateRequest, is_transient

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


class _SampleSchema(BaseModel):
    title: str
    count: int


def _response(
    content: str,
    *,
    model: str = "test-model",
    request_id: str = "req-1",
    prompt_tokens: int = 3,
    completion_tokens: int = 5,
) -> dict[str, Any]:
    return {
        "id": request_id,
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


class FakeTransport:
    """A recorded sequence of responses; an ``Exception`` item is raised instead."""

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


def _client(transport: FakeTransport, *, api_key: str | None = None) -> LLMClient:
    return LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        api_key=api_key,
        post=transport,
        retry_delay=0.0,
    )


async def _collect(stream: AsyncIterator[str]) -> str:
    return "".join([chunk async for chunk in stream])


# ----------------------------------------------------------------- extract


def test_extract_happy_path_usage_and_provenance() -> None:
    transport = FakeTransport([_response('{"title": "hi", "count": 2}')])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    result = asyncio.run(inference.extract("content", _SampleSchema, task="memory.interpret"))

    assert result.value == _SampleSchema(title="hi", count=2)
    assert result.confidence is None
    assert result.calibrated is False
    assert result.provenance.adapter == "llm"
    assert result.provenance.model == "test-model"
    assert result.provenance.request_id == "req-1"
    assert result.provenance.at == FIXED_TIME
    _, _, body, _ = transport.calls[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0


def test_extract_retries_once_on_invalid_json_then_succeeds() -> None:
    transport = FakeTransport([_response("not json"), _response('{"title": "ok", "count": 1}')])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    result = asyncio.run(inference.extract("content", _SampleSchema, task="memory.interpret"))

    assert result.value == _SampleSchema(title="ok", count=1)
    assert len(transport.calls) == 2
    retry_messages = transport.calls[1][2]["messages"]
    assert retry_messages[-1]["role"] == "user"
    assert "invalid" in retry_messages[-1]["content"]


def test_extract_raises_after_two_invalid_answers() -> None:
    transport = FakeTransport([_response("nope"), _response("still nope")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError, match=r"extract task=memory\.interpret"):
        asyncio.run(inference.extract("content", _SampleSchema, task="memory.interpret"))


# ----------------------------------------------------------------- decide


def test_decide_normalises_probabilities_over_requested_options() -> None:
    transport = FakeTransport([_response('{"value": "b", "probabilities": {"a": 2, "b": 6}}')])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    decision = asyncio.run(
        inference.decide(DecideRequest("state", "q", ("a", "b", "c"), "surface.command"))
    )

    assert decision.value == "b"
    assert decision.probabilities == {"a": 0.25, "b": 0.75, "c": 0.0}
    assert sum(decision.probabilities.values()) == pytest.approx(1.0)
    assert decision.calibrated is False


def test_decide_all_zero_probabilities_puts_one_on_value() -> None:
    transport = FakeTransport([_response('{"value": "a", "probabilities": {"a": 0, "b": 0}}')])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    decision = asyncio.run(inference.decide(DecideRequest("s", "q", ("a", "b"), "t")))

    assert decision.probabilities == {"a": 1.0, "b": 0.0}


def test_decide_retries_once_when_value_is_not_an_option() -> None:
    transport = FakeTransport(
        [_response('{"value": "z"}'), _response('{"value": "a", "probabilities": {"a": 1}}')]
    )
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    decision = asyncio.run(inference.decide(DecideRequest("s", "q", ("a", "b"), "t")))

    assert decision.value == "a"
    assert len(transport.calls) == 2


def test_decide_raises_after_two_bad_values() -> None:
    transport = FakeTransport([_response('{"value": "z"}'), _response('{"value": "z"}')])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError, match="decide task=t"):
        asyncio.run(inference.decide(DecideRequest("s", "q", ("a", "b"), "t")))


@pytest.mark.parametrize("raw", [" Attend ", "ATTEND", "'attend'"])
def test_decide_maps_a_near_miss_answer_to_the_option(raw: str) -> None:
    content = json.dumps({"value": raw, "probabilities": {}})
    transport = FakeTransport([_response(content)])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    decision = asyncio.run(
        inference.decide(DecideRequest("s", "q", ("ignore", "attend"), "runtime.triage"))
    )

    assert decision.value == "attend"
    assert len(transport.calls) == 1  # matched on the first answer; no retry


def test_decide_normalises_near_miss_probability_keys() -> None:
    content = json.dumps({"value": " AttEnd ", "probabilities": {"IGNORE": 1, "`attend`": 3}})
    transport = FakeTransport([_response(content)])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    decision = asyncio.run(
        inference.decide(DecideRequest("s", "q", ("ignore", "attend"), "runtime.triage"))
    )

    assert decision.value == "attend"
    assert decision.probabilities == {"ignore": 0.25, "attend": 0.75}


# ----------------------------------------------------------------- generate


def test_generate_returns_usage_and_provenance() -> None:
    transport = FakeTransport([_response("hello there")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    generation = asyncio.run(
        inference.generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="ack.request")
        )
    )

    assert generation.text == "hello there"
    assert generation.usage.input_tokens == 3
    assert generation.usage.output_tokens == 5
    assert generation.provenance.adapter == "llm"
    assert generation.provenance.model == "test-model"


def test_generate_prepends_framing_for_a_known_task() -> None:
    transport = FakeTransport([_response("ok")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    asyncio.run(
        inference.generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="surface.action")
        )
    )

    messages = transport.calls[0][2]["messages"]
    assert messages[0]["role"] == "system"
    assert "playbook" in messages[0]["content"]


def test_memory_interpret_framing_names_events_and_plans_for_a_batch() -> None:
    framing = framing_for("memory.interpret")

    assert "events" in framing
    assert "plans" in framing


def test_action_framing_allows_the_standard_commands() -> None:
    assert "standard_commands" in framing_for("surface.action")
    assert "allowed_commands" in framing_for("surface.action_plan")


def test_action_plan_framing_requires_an_authorized_scope_for_effects() -> None:
    assert "authorized_scope" in framing_for("surface.action_plan")


def test_dispatch_framing_names_the_completed_outcome_and_the_declaring_app() -> None:
    framing = framing_for("dispatch.run")

    assert "outcome: completed" in framing
    assert "declares its tool" in framing


def test_generate_does_not_send_json_mode() -> None:
    transport = FakeTransport([_response("ok")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    asyncio.run(
        inference.generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="ack.request")
        )
    )

    assert "response_format" not in transport.calls[0][2]


def test_stream_yields_the_whole_text_once() -> None:
    transport = FakeTransport([_response("one piece")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)
    request = GenerateRequest(messages=(ChatMessage("user", "hi"),), task="converse.reply")

    streamed = asyncio.run(_collect(inference.stream(request)))

    assert streamed == "one piece"
    assert len(transport.calls) == 1


# ----------------------------------------------------------------- transport


def test_retry_on_429_then_success() -> None:
    transport = FakeTransport(
        [
            urllib.error.HTTPError("http://x", 429, "Too Many", email.message.Message(), None),
            _response('{"title": "t", "count": 1}'),
        ]
    )
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    result = asyncio.run(inference.extract('{"title": "t", "count": 1}', _SampleSchema, task="t"))

    assert result.value == _SampleSchema(title="t", count=1)
    assert len(transport.calls) == 2


def test_retry_on_timeout_then_error() -> None:
    transport = FakeTransport([TimeoutError("slow"), TimeoutError("slow")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError, match="task=t failed: TimeoutError"):
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))


def test_timeout_on_both_attempts_is_transient() -> None:
    transport = FakeTransport([TimeoutError("slow"), TimeoutError("slow")])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError) as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert isinstance(info.value, LLMTransientError)
    assert is_transient(info.value) is True
    assert len(transport.calls) == 2


def test_connection_error_on_both_attempts_is_transient() -> None:
    transport = FakeTransport(
        [
            urllib.error.URLError(ConnectionRefusedError("refused")),
            urllib.error.URLError(ConnectionRefusedError("refused")),
        ]
    )
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError) as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert isinstance(info.value, LLMTransientError)
    assert is_transient(info.value) is True
    assert len(transport.calls) == 2


@pytest.mark.parametrize("code", [503, 429])
def test_service_and_rate_limit_errors_on_both_attempts_are_transient(code: int) -> None:
    transport = FakeTransport(
        [
            urllib.error.HTTPError("http://x", code, "boom", email.message.Message(), None),
            urllib.error.HTTPError("http://x", code, "boom", email.message.Message(), None),
        ]
    )
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError) as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert isinstance(info.value, LLMTransientError)
    assert is_transient(info.value) is True
    assert len(transport.calls) == 2


def test_http_400_is_permanent() -> None:
    transport = FakeTransport(
        [
            urllib.error.HTTPError("http://x", 400, "bad", email.message.Message(), None),
            urllib.error.HTTPError("http://x", 400, "bad", email.message.Message(), None),
        ]
    )
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError) as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert isinstance(info.value, LLMTransientError) is False
    assert is_transient(info.value) is False
    assert len(transport.calls) == 1


def test_response_without_choices_is_permanent() -> None:
    transport = FakeTransport([{"model": "test-model", "id": "req-1"}])
    inference = LLMInference(_client(transport), clock=_fixed_clock)

    with pytest.raises(LLMError, match="no choices") as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert is_transient(info.value) is False
    assert len(transport.calls) == 1


def test_authorization_header_only_when_key_is_set() -> None:
    with_key = FakeTransport([_response("ok")])
    asyncio.run(
        LLMInference(_client(with_key, api_key="secret"), clock=_fixed_clock).generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="ack.request")
        )
    )
    assert with_key.calls[0][1] == {"Authorization": "Bearer secret"}

    without_key = FakeTransport([_response("ok")])
    asyncio.run(
        LLMInference(_client(without_key), clock=_fixed_clock).generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="ack.request")
        )
    )
    assert without_key.calls[0][1] == {}


def test_api_key_never_appears_in_error_text() -> None:
    secret = "super-secret-key"
    transport = FakeTransport(
        [
            urllib.error.HTTPError("http://x", 500, "boom", email.message.Message(), None),
            urllib.error.HTTPError("http://x", 500, "boom", email.message.Message(), None),
        ]
    )
    inference = LLMInference(_client(transport, api_key=secret), clock=_fixed_clock)

    with pytest.raises(LLMError) as info:
        asyncio.run(inference.extract("x", _SampleSchema, task="t"))

    assert secret not in str(info.value)
    assert "HTTP 500" in str(info.value)


def test_transport_is_run_with_the_configured_timeout() -> None:
    transport = FakeTransport([_response("ok")])
    client = LLMClient(
        base_url="http://x/v1",
        model="m",
        post=transport,
        timeout=7.0,
        retry_delay=0.0,
    )

    asyncio.run(
        LLMInference(client, clock=_fixed_clock).generate(
            GenerateRequest(messages=(ChatMessage("user", "hi"),), task="ack.request")
        )
    )

    assert transport.calls[0][3] == 7.0


@pytest.mark.live
def test_live_extract_beat8_client_dinner() -> None:
    """One real extract against the endpoint (see AGENTS.md §10). Skipped without a base URL."""
    base_url = os.environ.get("PPMA_LLM_BASE_URL")
    if not base_url:
        pytest.skip("PPMA_LLM_BASE_URL is not set")
    client = LLMClient(
        base_url=base_url,
        model=os.environ.get("PPMA_LLM_MODEL", "DeepSeek-V4.1-Flash"),
        api_key=os.environ.get("PPMA_LLM_API_KEY") or None,
        timeout=float(os.environ.get("PPMA_LLM_TIMEOUT", "120")),
    )
    inference = LLMInference(client, clock=lambda: datetime.now(UTC))

    class Appointment(BaseModel):
        title: str
        starts_at: str | None = None

    result = asyncio.run(
        inference.extract(
            "Client dinner confirmed, Thu 19:00", Appointment, task="memory.interpret"
        )
    )

    assert isinstance(result.value, Appointment)
    assert result.value.title
    assert result.calibrated is False
    assert result.provenance.adapter == "llm"
