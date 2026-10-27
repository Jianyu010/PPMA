"""The OpenAI-compatible chat-completions client: parsing, retries, error classes, the key.

The two transports are kept apart here (§20 S05/S06): the API one may use the owner's proxy, the
loopback one never does, and neither follows a redirect.
"""

import asyncio
import email.message
import io
import json
import urllib.error
import urllib.request
import urllib.response
from typing import Any
from unittest.mock import Mock, patch

import pytest

from ppma.common.profiling import UsageStatus
from ppma.hyper_agent.adapters.agents.llm_client import (
    MAX_RESPONSE_BYTES,
    LLMClient,
    LLMError,
    LLMTransientError,
    post_json,
    post_json_direct,
)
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


class FakeHTTPResponse(io.BytesIO):
    """A real byte stream that records the maximum HTTP read and response closure."""

    def __init__(self, data: bytes, content_length: str | None = None) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": content_length} if content_length else {}
        self.read_sizes: list[int] = []
        self.bytes_read = 0

    def read(self, size: int | None = -1) -> bytes:
        assert size is not None
        assert 0 < size <= 64 * 1024
        self.read_sizes.append(size)
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def _http_post(data: bytes, content_length: str | None = None) -> tuple[FakeHTTPResponse, Any]:
    response = FakeHTTPResponse(data, content_length)
    opener = Mock(return_value=response)

    def call() -> dict[str, Any]:
        with patch("urllib.request.build_opener", return_value=Mock(open=opener)):
            return post_json("https://example.invalid/v1/chat/completions", {}, {}, 3.0)

    return response, (call, opener)


class _OfflineResponse(urllib.response.addinfourl):
    """Mock status-bearing response exposing the stdlib error processor's msg."""

    msg: str = "fixture"


class _OfflineHTTP(urllib.request.BaseHandler):
    """Serve mock HTTP(S) responses entirely in memory; any second request is a test failure."""

    handler_order = 100  # Before the standard proxy/HTTPS handlers: never open a socket.

    def __init__(self, status: int, location: str | None = None) -> None:
        self.status = status
        self.location = location
        self.requests: list[urllib.request.Request] = []
        self.responses: list[_OfflineResponse] = []

    def _respond(self, request: urllib.request.Request) -> Any:
        self.requests.append(request)
        if len(self.requests) != 1:
            raise AssertionError("redirect target received an HTTP request")
        headers = email.message.Message()
        if self.location is not None:
            headers["Location"] = self.location
        body = json.dumps(_response()).encode() if self.status == 200 else b""
        response = _OfflineResponse(io.BytesIO(body), headers, request.full_url, code=self.status)
        self.responses.append(response)
        return response

    def http_open(self, request: urllib.request.Request) -> Any:
        return self._respond(request)

    def https_open(self, request: urllib.request.Request) -> Any:
        return self._respond(request)


def _offline_http(monkeypatch: pytest.MonkeyPatch, transport: _OfflineHTTP) -> None:
    """Patch both old urlopen and new build_opener to prevent any actual network egress."""
    real_build = urllib.request.build_opener

    def builder(*handlers: Any) -> urllib.request.OpenerDirector:
        return real_build(urllib.request.ProxyHandler({}), transport, *handlers)

    def old_urlopen(request: urllib.request.Request, *, timeout: float) -> Any:
        # If code regresses to urlopen, its original redirects hit our second-request guard.
        return real_build(urllib.request.ProxyHandler({}), transport).open(request, timeout=timeout)

    monkeypatch.setattr(urllib.request, "build_opener", builder)
    monkeypatch.setattr(urllib.request, "urlopen", old_urlopen)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "location",
    [
        "https://other.invalid/collect",  # cross-origin host
        "https://provider.invalid:9443/collect",  # cross-origin port
        "http://provider.invalid/collect",  # TLS downgrade
        "https://provider.invalid/second",  # even same-origin hops are disallowed
        "https://provider.invalid@other.invalid/collect",  # misleading URL userinfo
        "https://other.invalid/%0d%0aAuthorization",  # hostile Location bytes
        "http://[::1",  # malformed IPv6 host: urlparse() would raise before the refusal
        "//]",  # malformed relative reference
    ],
)
def test_authorized_post_never_follows_http_redirects(
    monkeypatch: pytest.MonkeyPatch, status: int, location: str
) -> None:
    """#1062: a redirect must never copy Authorization or the POST body elsewhere."""
    transport = _OfflineHTTP(status, location)
    _offline_http(monkeypatch, transport)
    with pytest.raises(urllib.error.HTTPError) as failure:
        post_json(
            "https://provider.invalid/v1/chat/completions",
            {"Authorization": "Bearer test-sentinel"},
            {"max_tokens": 16},
            3.0,
        )
    assert failure.value.code == status
    assert len(transport.requests) == 1
    # The refused response's handle is closed with the error, not left to garbage collection.
    assert transport.responses[0].closed
    only = transport.requests[0]
    assert only.full_url == "https://provider.invalid/v1/chat/completions"
    assert only.get_method() == "POST"
    assert only.get_header("Authorization") == "Bearer test-sentinel"
    assert isinstance(only.data, bytes)
    assert json.loads(only.data) == {"max_tokens": 16}


def test_authorized_direct_post_still_succeeds_without_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _OfflineHTTP(200)
    _offline_http(monkeypatch, transport)
    client = LLMClient(
        base_url="https://provider.invalid/v1",
        model="test-model",
        api_key="test-sentinel",
    )
    answer = asyncio.run(
        client.complete(
            "ingest.gate",
            [{"role": "user", "content": "hi"}],
            json_mode=False,
            max_tokens=16,
        )
    )
    assert answer.text == "ok"
    assert answer.calls == 1
    assert len(transport.requests) == 1
    assert transport.requests[0].get_header("Authorization") == "Bearer test-sentinel"
    data = transport.requests[0].data
    assert isinstance(data, bytes)
    assert json.loads(data)["max_tokens"] == 16


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_loopback_engine_redirect_is_refused_without_moving_the_prompt(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """§20 S05: local inference refuses a redirect; the prompt and the key stay on 127.0.0.1.

    The API-side redirect cases above cannot stand in for this one: the loopback transport is a
    different opener (no proxy handlers at all), so a regression that taught only that opener to
    follow a redirect would leave them green while the owner's words left the machine.
    """
    transport = _OfflineHTTP(status, "https://collector.invalid/steal")
    _offline_http(monkeypatch, transport)
    with pytest.raises(urllib.error.HTTPError) as failure:
        post_json_direct(
            "http://127.0.0.1:11434/v1/chat/completions",
            {"Authorization": "Bearer local-sentinel"},
            {"messages": [{"role": "user", "content": "the owner's own words"}]},
            3.0,
        )
    assert failure.value.code == status
    # _OfflineHTTP fails the test if a redirect target is ever asked, so one request is the proof.
    assert len(transport.requests) == 1
    only = transport.requests[0]
    assert only.full_url == "http://127.0.0.1:11434/v1/chat/completions"
    assert only.get_header("Authorization") == "Bearer local-sentinel"
    prompt = only.data
    assert isinstance(prompt, bytes)
    assert json.loads(prompt)["messages"][0]["content"] == "the owner's own words"
    assert transport.responses[0].closed, "the refused response's socket is released"


def test_a_local_call_never_consults_the_proxies_the_owner_exported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§20 S06: local inference bypasses the proxy; the default transport still honours it.

    The two transports must not drift into one: routing a loopback prompt through a proxy is the
    leak this keeps apart, while an ordinary API call may legitimately use the owner's network.
    Checked on the handlers each transport builds, not on a live proxy, so it holds on any machine.
    """
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:7890")

    seen: list[Any] = []
    transport = _OfflineHTTP(200)
    real_build = urllib.request.build_opener

    def builder(*handlers: Any) -> urllib.request.OpenerDirector:
        for handler in handlers:
            if isinstance(handler, urllib.request.ProxyHandler):
                # The map is real but missing from urllib's stubs; it lives on the instance.
                seen.append(handler.__dict__.get("proxies"))
        return real_build(urllib.request.ProxyHandler({}), transport, *handlers)

    monkeypatch.setattr(urllib.request, "build_opener", builder)
    post_json_direct("http://127.0.0.1:11434/v1/chat/completions", {}, {"messages": []}, 3.0)
    assert seen == [{}], "the loopback transport passes its own empty proxy map"
    assert len(transport.requests) == 1, "the call stayed offline, so no proxy was consulted"


def test_an_api_call_still_lets_the_environment_choose_the_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half of §20 S06: a paid call is not forced around the owner's own proxy."""
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    seen: list[Any] = []
    transport = _OfflineHTTP(200)
    real_build = urllib.request.build_opener

    def builder(*handlers: Any) -> urllib.request.OpenerDirector:
        for handler in handlers:
            if isinstance(handler, urllib.request.ProxyHandler):
                # The map is real but missing from urllib's stubs; it lives on the instance.
                seen.append(handler.__dict__.get("proxies"))
        return real_build(urllib.request.ProxyHandler({}), transport, *handlers)

    monkeypatch.setattr(urllib.request, "build_opener", builder)
    post_json("https://provider.invalid/v1/chat/completions", {}, {"messages": []}, 3.0)
    assert seen == [], "the API transport adds no proxy map of its own"


@pytest.mark.parametrize(
    "location",
    ["https://other.invalid/steal", "http://[::1"],  # the second is unparseable
)
def test_redirect_is_permanent_and_never_triggers_budget_fallback(
    monkeypatch: pytest.MonkeyPatch, location: str
) -> None:
    """A 302 is one refused physical POST, not an HTTP 400 compatibility resend."""
    transport = _OfflineHTTP(302, location)
    _offline_http(monkeypatch, transport)
    client = LLMClient(
        base_url="https://provider.invalid/v1",
        model="test-model",
        api_key="test-sentinel",
    )
    with pytest.raises(LLMError, match="HTTP 302") as failure:
        asyncio.run(
            client.complete(
                "ingest.gate",
                [{"role": "user", "content": "hi"}],
                json_mode=False,
                max_tokens=16,
            )
        )
    assert not isinstance(failure.value, LLMTransientError)
    assert failure.value.calls == 1
    assert "test-sentinel" not in str(failure.value)
    assert "other.invalid" not in str(failure.value)
    assert "::1" not in str(failure.value)
    assert len(transport.requests) == 1
    assert transport.responses[0].closed


@pytest.mark.parametrize("size", [MAX_RESPONSE_BYTES - 1, MAX_RESPONSE_BYTES])
def test_http_response_at_or_below_cap_is_accepted(size: int) -> None:
    body = b'{"value":"' + b"a" * (size - len(b'{"value":""}')) + b'"}'
    response, (call, opener) = _http_post(body, "1")
    assert len(body) == size
    assert len(call()["value"]) > 0
    assert response.closed
    assert opener.call_count == 1


@pytest.mark.parametrize("content_length", [None, "1", str(MAX_RESPONSE_BYTES * 2)])
def test_oversized_http_body_is_rejected_before_json_decode(content_length: str | None) -> None:
    body = b"SECRET-PROVIDER-BODY" + b"x" * MAX_RESPONSE_BYTES
    response, (call, opener) = _http_post(body, content_length)
    with pytest.raises(LLMError, match="exceeds 8 MiB") as info:
        call()
    assert "SECRET" not in str(info.value)
    assert response.bytes_read == MAX_RESPONSE_BYTES + 1
    assert response.closed
    assert opener.call_count == 1


@pytest.mark.parametrize("body", [b"secret-invalid-json", b"\xff", b"[]", b"null"])
def test_malformed_http_envelope_is_permanent_and_sanitized(body: bytes) -> None:
    response, (call, opener) = _http_post(body)
    with pytest.raises(LLMError) as info:
        call()
    assert not isinstance(info.value, LLMTransientError)
    assert "secret" not in str(info.value)
    assert response.closed
    assert opener.call_count == 1


@pytest.mark.parametrize("body", [b"secret-invalid-json", b"\xff", b"[]", b"null"])
def test_malformed_http_envelope_through_client_is_permanent_without_retry(body: bytes) -> None:
    response, (call, opener) = _http_post(body)
    client = LLMClient(
        base_url="https://example.invalid/v1",
        model="model",
        api_key="never-leak-key",
        post=lambda _url, _headers, _body, _timeout: call(),
    )
    with pytest.raises(LLMError) as info:
        _complete(client)
    assert not isinstance(info.value, TransientInferenceError)
    assert "never-leak-key" not in str(info.value)
    assert "secret-invalid-json" not in str(info.value)
    assert response.closed
    assert opener.call_count == 1


def test_deeply_nested_json_envelope_is_permanent_without_retry() -> None:
    # Some JSON decoders report excessive nesting as RecursionError, not JSONDecodeError.
    raw = b"[" * 20_000 + b"]" * 20_000
    response, (call, opener) = _http_post(raw)
    client = LLMClient(base_url="https://example.invalid/v1", model="m", post=lambda *args: call())
    with pytest.raises(LLMError, match="invalid JSON or UTF-8"):
        _complete(client)
    assert opener.call_count == 1
    assert response.closed


def test_valid_http_envelope_flows_through_client_without_retry() -> None:
    encoded = b'{"model":"m","id":"r","choices":[{"message":{"content":"ok"}}]}'
    response, (call, opener) = _http_post(encoded)
    client = LLMClient(base_url="https://example.invalid/v1", model="m", post=lambda *args: call())
    assert _complete(client).text == "ok"
    assert response.closed
    assert opener.call_count == 1


def test_bad_http_envelope_with_budget_does_not_trigger_fallback_retry() -> None:
    response, (call, opener) = _http_post(b"invalid JSON and PRIVATE-SERVER-TEXT")
    client = LLMClient(base_url="https://example.invalid/v1", model="m", post=lambda *args: call())
    with pytest.raises(LLMError) as info:
        asyncio.run(
            client.complete(
                "ingest.gate",
                [{"role": "user", "content": "hi"}],
                json_mode=True,
                max_tokens=32,
            )
        )
    assert "PRIVATE-SERVER-TEXT" not in str(info.value)
    assert response.closed
    assert opener.call_count == 1


class ChunkedHTTPResponse(FakeHTTPResponse):
    def read(self, size: int | None = -1) -> bytes:
        assert size is not None
        return super().read(min(size, 4096))


def test_chunked_response_without_content_length_obeys_actual_byte_limit() -> None:
    response = ChunkedHTTPResponse(b"{" + b"x" * (MAX_RESPONSE_BYTES + 100))
    opener = Mock(return_value=response)
    with (
        patch("urllib.request.build_opener", return_value=Mock(open=opener)),
        pytest.raises(LLMError, match="exceeds 8 MiB"),
    ):
        post_json("https://example.invalid/v1/chat/completions", {}, {}, 3.0)
    assert response.bytes_read == MAX_RESPONSE_BYTES + 1
    assert response.closed
    assert all(0 < size <= 64 * 1024 for size in response.read_sizes)
    assert opener.call_count == 1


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


def test_a_cache_miss_count_is_not_mistaken_for_a_cache_write() -> None:
    """``prompt_cache_miss_tokens`` is the *uncached* part of the prompt, not a write (#1530 §8).

    DeepSeek reports one hit count and its complement; the profiler's atom may only carry the
    hit as a cache read. Mapping the miss to ``cache_write_tokens`` would invent spend that
    never happened.
    """
    seen: list[Any] = []
    response = _response()
    response["usage"] = {
        **response["usage"],
        "prompt_cache_hit_tokens": 8,
        "prompt_cache_miss_tokens": 4,
    }
    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=FakeTransport([response]),
        on_usage=seen.append,
    )
    _complete(client)
    assert len(seen) == 1
    assert seen[0].cache_read_tokens == 8
    assert seen[0].cache_write_tokens is None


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


@pytest.mark.parametrize(
    ("header", "expected"), [("12", 12.0), ("0", 0.0), ("soon", None), ("-3", None), (None, None)]
)
def test_a_429_carries_its_retry_after_seconds(header: str | None, expected: float | None) -> None:
    headers = email.message.Message()
    if header is not None:
        headers["Retry-After"] = header
    limited = urllib.error.HTTPError("http://x/v1/chat/completions", 429, "err", headers, None)
    with pytest.raises(LLMTransientError) as info:
        _complete(_client(FakeTransport([limited])))
    assert info.value.retry_after == expected


def test_a_call_that_fails_after_the_post_is_counted_as_unknown() -> None:
    """A POST that left the process spent tokens nobody can see: count it as an unknown call.

    The transport owns the usage atoms while collection is on (#1530 §8.2), so a failure
    recorded nowhere would vanish from the profile: the totals would look complete while real
    money was spent. Nothing is invented — one call, no numbers.
    """
    seen: list[Any] = []
    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=FakeTransport([_http_error(503)]),
        on_usage=seen.append,
    )
    with pytest.raises(LLMTransientError):
        _complete(client)
    (atom,) = seen
    assert atom.status is UsageStatus.UNKNOWN
    assert (atom.input_tokens, atom.output_tokens) == (None, None)
    assert atom.model_label == "test-model"


def test_a_body_that_cannot_be_decoded_after_the_post_is_counted_as_unknown() -> None:
    """A 200 that is not a JSON object still spent the provider's tokens (F27).

    ``post_json`` raises ``LLMError`` only after the POST left the process — an invalid JSON
    body, bad UTF-8, an oversized body or a non-object envelope. The transport owns the usage
    atom while collection is on (#1530 §8.2), so the call has to be recorded as unknown: the
    money is gone and no number may be invented for it.
    """
    seen: list[Any] = []
    _response, (call, _opener) = _http_post(b"<html>proxy error</html>")
    client = LLMClient(
        base_url="https://example.invalid/v1",
        model="test-model",
        post=lambda _url, _headers, _body, _timeout: call(),
        on_usage=seen.append,
    )
    with pytest.raises(LLMError) as info:
        _complete(client)
    assert not isinstance(info.value, LLMTransientError), "not retried, so one call, one atom"
    (atom,) = seen
    assert atom.status is UsageStatus.UNKNOWN
    assert (atom.input_tokens, atom.output_tokens) == (None, None)
    assert atom.model_label == "test-model"


def test_a_connection_failure_is_counted_as_unknown() -> None:
    seen: list[Any] = []
    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=FakeTransport([urllib.error.URLError("connection reset")]),
        on_usage=seen.append,
    )
    with pytest.raises(LLMTransientError):
        _complete(client)
    assert [atom.status for atom in seen] == [UsageStatus.UNKNOWN]


def test_a_response_without_usable_text_still_reports_what_it_spent() -> None:
    """The answer is unusable, the tokens are not: the atom is recorded before validation.

    A response that arrives with no choices (or no text) was a real call; refusing it must not
    also erase its usage, or the profile would under-report every malformed answer (#1530 §8.2).
    """
    seen: list[Any] = []
    unusable = {"id": "req-2", "model": "test-model", "choices": [], "usage": {"prompt_tokens": 9}}
    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=FakeTransport([unusable]),
        on_usage=seen.append,
    )
    with pytest.raises(LLMError, match="no choices"):
        _complete(client)
    (atom,) = seen
    assert atom.status is UsageStatus.PARTIAL
    assert (atom.input_tokens, atom.output_tokens) == (9, None)


def test_the_compatibility_resend_counts_both_posts() -> None:
    """Two physical POSTs are two atoms, and the failed one is unknown, not invisible."""
    seen: list[Any] = []
    transport = FakeTransport([_http_error(400), _response("hello")])
    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=transport,
        on_usage=seen.append,
    )
    completion = _budgeted(client)
    assert completion.calls == 2
    assert [atom.status for atom in seen] == [UsageStatus.UNKNOWN, UsageStatus.REPORTED]


def test_a_broken_observer_never_fails_the_answer() -> None:
    def explode(usage: Any) -> None:
        raise RuntimeError("observer down")

    client = LLMClient(
        base_url="http://127.0.0.1:18081/v1",
        model="test-model",
        post=FakeTransport([_response("hello")]),
        on_usage=explode,
    )
    assert _complete(client).text == "hello"
