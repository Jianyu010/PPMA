"""Offline real-HTTP conformance for OpenAIAgent against a fake server (#161).

Unlike injected-transport tests, these exercise urllib's actual error mapping.
All requests stay on a transient 127.0.0.1 listener; no provider calls occur.
"""

from __future__ import annotations

import asyncio
import socket
import urllib.error
import urllib.request
from datetime import UTC, datetime
from time import monotonic
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, post_json
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskBudget,
    AskRequest,
    EngineTrust,
    JsonShape,
    NotClearedError,
    PermanentInferenceError,
    TransientInferenceError,
    TrustLevel,
)
from tests.hyper_agent.conformance.fake_http_engine import (
    MAX_REQUEST_BYTES,
    EngineReply,
    fake_http_engine,
)

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"enum": ["digest", "noise"]}},
    "required": ["verdict"],
    "additionalProperties": False,
}


def _ask(base_url: str) -> OpenAIAgent:
    """Make a real socket-backed agent without provider auth or retry wrappers."""
    return OpenAIAgent(
        LLMClient(base_url=base_url, model="fake-conformance-model"),
        clock=lambda: datetime.now(UTC),
    )


def _request(*, budget_seconds: float = 1.0) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="conformance-test",
        question="classify this",
        shape=JsonShape(SCHEMA),
        budget=AskBudget(max_seconds=budget_seconds),
    )


def test_valid_wire_answer_stamps_provenance_usage_and_one_call() -> None:
    """The true HTTP path preserves model/id, tokens and shape."""
    with fake_http_engine([EngineReply()]) as engine:
        result = asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 1
        assert len(engine.requests) == 1
        assert engine.requests[0]["model"] == "fake-conformance-model"
    assert result.json == {"verdict": "digest"}
    assert result.text is None
    assert result.options is None
    assert result.provenance.adapter == "openai"
    assert result.provenance.model == "fake-conformance-model"
    assert result.provenance.request_id == "fake-http-engine-1"
    assert result.calibrated is False
    assert (result.usage.input_tokens, result.usage.output_tokens) == (3, 5)
    assert result.calls == 1


def test_one_shape_reask_consumes_exactly_two_physical_requests() -> None:
    """One malformed shape is repaired once, with no hidden third request."""
    with fake_http_engine([EngineReply(content='{"verdict":"wrong"}'), EngineReply()]) as engine:
        answer = asyncio.run(_ask(engine.base_url).ask(_request()))
        assert answer.json == {"verdict": "digest"}
        assert answer.calls == 2
        assert engine.calls == 2
        assert len(engine.requests[1]["messages"]) > len(engine.requests[0]["messages"])


def test_two_bad_shapes_are_terminal_after_exactly_two_posts() -> None:
    """Repeated wrong schema must not be accepted or retried indefinitely."""
    with fake_http_engine([EngineReply(content="{}"), EngineReply(content="{}")]) as engine:
        with pytest.raises(AnswerShapeError):
            asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 2


@pytest.mark.parametrize("status", [429, 500, 503])
def test_http_transient_failure_is_single_post(status: int) -> None:
    """Policy owns retries: raw adapters must surface 429/5xx as transient."""
    with fake_http_engine([EngineReply(status=status), EngineReply()]) as engine:
        with pytest.raises(TransientInferenceError):
            asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 1


@pytest.mark.parametrize("status", [400, 401])
def test_http_permanent_failure_is_not_retried(status: int) -> None:
    """Permanent HTTP failures are not repaired with another engine call."""
    with fake_http_engine([EngineReply(status=status), EngineReply()]) as engine:
        with pytest.raises(PermanentInferenceError):
            asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 1


def test_malformed_http_payload_fails_permanently() -> None:
    """Transport-level malformed JSON is not mistaken for an answer shape reask."""
    with fake_http_engine([EngineReply(malformed_json=True), EngineReply()]) as engine:
        with pytest.raises(PermanentInferenceError):
            asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 1


def test_socket_disconnect_is_transient_not_a_bare_exception() -> None:
    """An abrupt server-side hangup becomes a typed transient error."""
    with fake_http_engine([EngineReply(disconnect=True), EngineReply()]) as engine:
        with pytest.raises(TransientInferenceError):
            asyncio.run(_ask(engine.base_url).ask(_request()))
        assert engine.calls == 1


def test_slow_http_response_observes_ask_budget() -> None:
    """Actual socket transport receives the ask's deadline, not a loose default."""
    timeouts: list[float] = []

    def observed_post(
        url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        timeouts.append(timeout)
        return post_json(url, headers, body, timeout)

    with fake_http_engine([EngineReply(delay_seconds=0.5)]) as engine:
        agent = OpenAIAgent(
            LLMClient(base_url=engine.base_url, model="fake-conformance-model", post=observed_post),
            clock=lambda: datetime.now(UTC),
        )
        start = monotonic()
        with pytest.raises(TransientInferenceError):
            asyncio.run(agent.ask(_request(budget_seconds=0.03)))
        assert timeouts == [0.03], "the 30 ms ask budget must reach the real socket"
        assert monotonic() - start < 0.3, "a 500 ms reply must not overrun the ask budget"
        assert engine.wait_for_calls(1, timeout=1.0), "the server must observe the physical POST"
        assert engine.calls == 1


@pytest.mark.parametrize(
    ("route", "body", "status", "logged"),
    [
        ("/missing", b'{"probe": true}', 404, [{"probe": True}]),
        ("/missing", b"{broken json", 404, []),
        ("/chat/completions", b"{broken json", 400, []),
        ("/chat/completions", b'{"probe":NaN}', 400, []),
        ("/chat/completions", b'{"probe":Infinity}', 400, []),
        ("/chat/completions", b'{"probe":-Infinity}', 400, []),
        ("/chat/completions", b'{"probe":1e999}', 400, []),
        ("/chat/completions", b'{"probe":-1e999}', 400, []),
        ("/chat/completions", b"[" * 5000, 400, []),
        ("/chat/completions", b"x" * (MAX_REQUEST_BYTES + 1), 413, []),
    ],
    ids=[
        "unknown-route",
        "unknown-route-unparseable",
        "broken-json",
        "nan",
        "infinity",
        "negative-infinity",
        "overflowing-float",
        "negative-overflowing-float",
        "deeply-nested",
        "oversized",
    ],
)
def test_rejected_http_requests_return_status_not_socket_reset(
    route: str, body: bytes, status: int, logged: list[dict[str, Any]]
) -> None:
    """Invalid/oversized local requests yield HTTP errors after consuming their bodies.

    The POST is always counted, so a probe sees that it went out, and no scripted reply is
    consumed. Only a body that parsed as a JSON object is logged — even on an unknown route,
    where the route rather than the body is what got refused.
    """
    with fake_http_engine([EngineReply()]) as engine:
        request = urllib.request.Request(
            f"{engine.base_url}{route}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=3)
        try:
            assert error.value.code == status
        finally:
            error.value.close()
        assert engine.calls == 1
        assert engine.requests == logged


def test_extremely_long_content_length_returns_413() -> None:
    """An all-digit header beyond Python's integer limit gets a bounded 413."""
    with fake_http_engine([EngineReply()]) as engine:
        netloc = engine.base_url.removeprefix("http://").split("/", 1)[0]
        host, port = netloc.rsplit(":", 1)
        with socket.create_connection((host, int(port)), timeout=2) as stream:
            stream.sendall(
                b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                + b"Content-Length: "
                + b"9" * 4301
                + b"\r\nConnection: close\r\n\r\n"
            )
            assert b" 413 " in stream.recv(512)
        assert engine.calls == 1
        assert engine.requests == []


def test_denied_trust_never_reaches_loopback_engine() -> None:
    """Sensitivity rejection has exactly zero physical sends."""
    with fake_http_engine([EngineReply()]) as engine:
        guarded = ClearedAgent(_ask(engine.base_url), EngineTrust.of(TrustLevel.CLOUD))
        request = AskRequest(
            task="ingest.gate",
            instructions="conformance-test",
            question="classify private health input",
            shape=JsonShape(SCHEMA),
            sensitivity=frozenset({"health"}),
        )
        with pytest.raises(NotClearedError):
            asyncio.run(guarded.ask(request))
        assert engine.calls == 0


def test_finite_json_float_is_accepted_without_losing_a_scripted_reply() -> None:
    """Strict finite parsing still accepts valid real-valued JSON numbers."""
    with fake_http_engine([EngineReply()]) as engine:
        request = urllib.request.Request(
            f"{engine.base_url}/chat/completions",
            data=b'{"probe":1e308}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            assert response.status == 200
        assert engine.calls == 1
        assert engine.requests[0]["probe"] == 1e308
