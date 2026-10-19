"""The OpenAI-compatible chat-completions client: parsing, retries, error classes, the key."""

import asyncio
import email.message
import urllib.error
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, LLMError, LLMTransientError
from ppma.hyper_agent.ports import TransientInferenceError


def _response(
    text: str = "ok", *, model: str = "test-model", request_id: str = "req-1"
) -> dict[str, Any]:
    return {
        "id": request_id,
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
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


def _http_error(code: int) -> Exception:
    return urllib.error.HTTPError(
        "http://x/v1/chat/completions", code, "err", email.message.Message(), None
    )


def _client(transport: FakeTransport, *, api_key: str | None = None) -> LLMClient:
    return LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        api_key=api_key,
        post=transport,
    )


def _complete(client: LLMClient, *, json_mode: bool = False) -> Any:
    return asyncio.run(
        client.complete("t", [{"role": "user", "content": "hi"}], json_mode=json_mode)
    )


def test_completion_carries_text_model_id_and_usage() -> None:
    transport = FakeTransport([_response("hello")])
    completion = _complete(_client(transport))
    assert completion.text == "hello"
    assert completion.model == "test-model"
    assert completion.request_id == "req-1"
    assert (completion.usage.input_tokens, completion.usage.output_tokens) == (12, 3)
    assert completion.usage.cache_read_tokens is None  # not reported: unknown, not zero (#776)
    assert completion.usage.cache_write_tokens is None
    url, _, body, timeout = transport.calls[0]
    assert url.endswith("/v1/chat/completions")
    assert body["model"] == "test-model"
    assert "response_format" not in body
    assert timeout == 120.0


@pytest.mark.parametrize(
    "extra",
    [
        {"prompt_tokens_details": {"cached_tokens": 8}},  # OpenAI
        {"prompt_cache_hit_tokens": 8, "prompt_cache_miss_tokens": 4},  # DeepSeek
        {"prompt_tokens_details": {"cached_tokens": "x"}, "prompt_cache_hit_tokens": 8},
    ],
)
def test_cached_prompt_tokens_are_reported_as_cache_reads(extra: dict[str, Any]) -> None:
    # #776: the cached part of prompt_tokens; chat completions report no cache writes.
    response = _response()
    response["usage"] = {**response["usage"], **extra}
    completion = _complete(_client(FakeTransport([response])))
    assert completion.usage.input_tokens == 12
    assert completion.usage.cache_read_tokens == 8
    assert completion.usage.cache_write_tokens is None


@pytest.mark.parametrize("bad", ["8", True, -1])
def test_a_malformed_cached_count_is_unknown_not_zero(bad: object) -> None:
    response = _response()
    response["usage"] = {**response["usage"], "prompt_tokens_details": {"cached_tokens": bad}}
    completion = _complete(_client(FakeTransport([response])))
    assert completion.usage.cache_read_tokens is None


def test_json_mode_sets_the_response_format() -> None:
    transport = FakeTransport([_response("{}")])
    _complete(_client(transport), json_mode=True)
    assert transport.calls[0][2]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("code", [429, 500, 503])
def test_service_and_rate_limit_errors_are_transient_after_one_post(code: int) -> None:
    # The client never retries on its own; the call policy does (ADR-0028 §6).
    transport = FakeTransport([_http_error(code), _response("unused")])
    with pytest.raises(LLMTransientError) as info:
        _complete(_client(transport))
    assert isinstance(info.value, TransientInferenceError)
    assert len(transport.calls) == 1


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError("down")])
def test_timeout_and_connection_errors_are_transient_after_one_post(error: Exception) -> None:
    transport = FakeTransport([error, _response("unused")])
    with pytest.raises(LLMTransientError):
        _complete(_client(transport))
    assert len(transport.calls) == 1


def test_http_400_is_permanent_and_not_retried() -> None:
    transport = FakeTransport([_http_error(400)])
    with pytest.raises(LLMError) as info:
        _complete(_client(transport))
    assert not isinstance(info.value, TransientInferenceError)
    assert len(transport.calls) == 1


def test_response_without_choices_or_text_is_permanent() -> None:
    with pytest.raises(LLMError, match="choices"):
        _complete(_client(FakeTransport([{"id": "x", "choices": []}])))
    with pytest.raises(LLMError, match="text"):
        _complete(_client(FakeTransport([{"choices": [{"message": {"content": None}}]}])))


def test_authorization_header_only_when_key_is_set() -> None:
    with_key = FakeTransport([_response()])
    _complete(_client(with_key, api_key="secret"))
    assert with_key.calls[0][1] == {"Authorization": "Bearer secret"}
    without_key = FakeTransport([_response()])
    _complete(_client(without_key))
    assert without_key.calls[0][1] == {}


def test_api_key_never_appears_in_error_text() -> None:
    transport = FakeTransport([_http_error(401)])
    with pytest.raises(LLMError) as info:
        _complete(_client(transport, api_key="top-secret-key"))
    assert "top-secret-key" not in str(info.value)
    assert "HTTP 401" in str(info.value)


def _budgeted(client: LLMClient) -> Any:
    return asyncio.run(
        client.complete(
            "t",
            [{"role": "user", "content": "hi"}],
            json_mode=True,
            max_tokens=2048,
            reasoning_effort="low",
        )
    )


def test_the_output_budget_reaches_the_request_body() -> None:
    # #688: an ask's max_tokens and effort go to the endpoint.
    transport = FakeTransport([_response("{}")])
    _budgeted(_client(transport))
    body = transport.calls[0][2]
    assert (body["max_tokens"], body["reasoning_effort"]) == (2048, "low")


def test_no_budget_sends_no_budget_fields() -> None:
    transport = FakeTransport([_response("ok")])
    _complete(_client(transport))
    assert not {"max_tokens", "reasoning_effort"} & set(transport.calls[0][2])


def test_an_answer_stopped_at_the_output_limit_is_marked_truncated() -> None:
    cut = _response('{"apply": [')
    cut["choices"][0]["finish_reason"] = "length"
    transport = FakeTransport([cut, _response("{}")])
    client = _client(transport)
    assert _budgeted(client).truncated
    assert not _budgeted(client).truncated


def test_an_endpoint_that_rejects_the_budget_fields_is_asked_again_without_them() -> None:
    # OpenAI's reasoning models reject max_tokens; other models reject reasoning_effort.
    transport = FakeTransport([_http_error(400), _response("{}"), _response("{}")])
    client = _client(transport)
    assert _budgeted(client).text == "{}"
    assert _budgeted(client).text == "{}"
    first, second, third = (call[2] for call in transport.calls)
    assert "max_tokens" in first
    assert not {"max_tokens", "reasoning_effort"} & set(second)
    assert not {"max_tokens", "reasoning_effort"} & set(third)  # remembered


def test_a_400_the_budget_fields_did_not_cause_is_raised_and_they_stay_on() -> None:
    transport = FakeTransport([_http_error(400), _http_error(400), _response("{}")])
    client = _client(transport)
    with pytest.raises(LLMError, match="HTTP 400"):
        _budgeted(client)
    _budgeted(client)
    assert "max_tokens" in transport.calls[2][2]


def test_a_transient_failure_with_budget_fields_is_not_resent_without_them() -> None:
    transport = FakeTransport([_http_error(503)])
    with pytest.raises(LLMTransientError):
        _budgeted(_client(transport))
    assert len(transport.calls) == 1


@pytest.mark.parametrize("message", [{"role": "assistant", "content": None}, {"role": "assistant"}])
def test_a_cap_spent_on_reasoning_is_a_truncated_empty_answer(message: dict[str, Any]) -> None:
    # PR #770 review F1: no content at all, stopped at the limit, is re-asked, not permanent.
    cut = _response()
    cut["choices"][0] = {"message": message, "finish_reason": "length"}
    completion = _budgeted(_client(FakeTransport([cut])))
    assert (completion.text, completion.truncated) == ("", True)


def test_no_content_without_the_limit_is_still_an_error() -> None:
    empty = _response()
    empty["choices"][0] = {
        "message": {"role": "assistant", "content": None},
        "finish_reason": "stop",
    }
    with pytest.raises(LLMError, match="no text content"):
        _budgeted(_client(FakeTransport([empty])))
