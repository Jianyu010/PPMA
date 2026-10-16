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
        retry_delay=0.0,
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
    url, _, body, timeout = transport.calls[0]
    assert url.endswith("/v1/chat/completions")
    assert body["model"] == "test-model"
    assert "response_format" not in body
    assert timeout == 120.0


def test_json_mode_sets_the_response_format() -> None:
    transport = FakeTransport([_response("{}")])
    _complete(_client(transport), json_mode=True)
    assert transport.calls[0][2]["response_format"] == {"type": "json_object"}


def test_retry_on_429_then_success() -> None:
    transport = FakeTransport([_http_error(429), _response("ok")])
    assert _complete(_client(transport)).text == "ok"
    assert len(transport.calls) == 2


@pytest.mark.parametrize("code", [429, 500, 503])
def test_service_and_rate_limit_errors_on_both_attempts_are_transient(code: int) -> None:
    transport = FakeTransport([_http_error(code), _http_error(code)])
    with pytest.raises(LLMTransientError) as info:
        _complete(_client(transport))
    assert isinstance(info.value, TransientInferenceError)
    assert len(transport.calls) == 2


def test_timeout_and_connection_errors_on_both_attempts_are_transient() -> None:
    transport = FakeTransport([TimeoutError(), TimeoutError()])
    with pytest.raises(LLMTransientError):
        _complete(_client(transport))
    transport = FakeTransport([ConnectionError("down"), ConnectionError("down")])
    with pytest.raises(LLMTransientError):
        _complete(_client(transport))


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
