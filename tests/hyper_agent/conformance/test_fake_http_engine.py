"""Offline real-HTTP conformance for OpenAIAgent against a fake server (#161).

Unlike injected-transport tests, these exercise urllib's actual error mapping.
All requests stay on a transient 127.0.0.1 listener; no provider calls occur.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from time import monotonic

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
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
from tests.hyper_agent.conformance.fake_http_engine import EngineReply, fake_http_engine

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
    assert result.text is None and result.options is None
    assert result.provenance.adapter == "openai"
    assert result.provenance.model == "fake-conformance-model"
    assert result.provenance.request_id == "fake-http-engine-1"
    assert result.calibrated is False
    assert (result.usage.input_tokens, result.usage.output_tokens) == (3, 5)
    assert result.calls == 1


def test_one_shape_reask_consumes_exactly_two_physical_requests() -> None:
    """One malformed shape is repaired once, with no hidden third request."""
    with fake_http_engine(
        [EngineReply(content='{"verdict":"wrong"}'), EngineReply()]
    ) as engine:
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
    """A delayed response exceeds the short socket timeout without blocking indefinitely."""
    with fake_http_engine([EngineReply(delay_seconds=0.3)]) as engine:
        start = monotonic()
        with pytest.raises(TransientInferenceError):
            asyncio.run(_ask(engine.base_url).ask(_request(budget_seconds=0.03)))
        assert monotonic() - start < 0.9
        assert engine.calls == 1


def test_denied_trust_never_reaches_loopback_engine() -> None:
    """Sensitivity rejection has exactly zero physical sends."""
    with fake_http_engine([EngineReply()]) as engine:
        guarded = ClearedAgent(
            _ask(engine.base_url), EngineTrust.of(TrustLevel.CLOUD)
        )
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
