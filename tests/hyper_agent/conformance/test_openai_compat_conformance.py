"""``AgentConformance`` for ``OpenAIAgent`` over a fake transport (no socket opens).

The existing ``LLMClient`` injection point (``post``) maps every :class:`EngineScript` onto the
OpenAI-compatible wire: an HTTP 429/5xx/4xx response, a timeout, a reset connection, malformed
content, or a slow engine that trips the ``AskBudget.max_seconds`` timeout the adapter forwards.
Bad config is the shared unresolvable ``data:`` attachment probe.
"""

from __future__ import annotations

import email.message
import json
import urllib.error
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from tests.hyper_agent.conformance.kit import (
    CUT_OFF_TOKENS,
    VALID_JSON,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _response(content: str) -> dict[str, Any]:
    return {
        "id": "conformance-req",
        "model": "conformance-model",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5},
    }


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://x", code, "boom", email.message.Message(), None)


class ScriptedTransport:
    """The injected ``LLMClient`` transport: one HTTP response (or failure) per call."""

    def __init__(self, script: EngineScript) -> None:
        self._script = script
        self._calls = 0

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self._calls += 1
        behaviour = self._script.behaviour
        if behaviour is EngineBehaviour.OK_JSON:
            return _response(json.dumps(self._script.value))
        if behaviour in (EngineBehaviour.OK_TEXT, EngineBehaviour.OK_OPTION):
            return _response(self._script.value)
        if behaviour is EngineBehaviour.INVALID_THEN_VALID:
            if self._calls == 1:
                return _response(json.dumps(self._script.bad))
            return _response(json.dumps(self._script.good))
        if behaviour is EngineBehaviour.INVALID_TWICE:
            return _response(json.dumps(self._script.bad))
        if behaviour is EngineBehaviour.TIMEOUT:
            raise TimeoutError("conformance: the engine timed out")
        if behaviour is EngineBehaviour.SLOW:
            seconds = self._script.seconds
            if seconds is not None and timeout < seconds:
                raise TimeoutError("conformance: the engine exceeded the budget")
            return _response("late")
        if behaviour is EngineBehaviour.HTTP_STATUS:
            status = self._script.status
            assert status is not None
            raise _http_error(status)
        if behaviour is EngineBehaviour.CONNECTION_DROPPED:
            raise ConnectionResetError("conformance: connection reset")
        if behaviour is EngineBehaviour.TRANSIENT_THEN_VALID:
            if self._calls == 1:
                raise _http_error(503)
            return _response(json.dumps(self._script.good))
        if behaviour is EngineBehaviour.CUT_OFF_TWICE:
            assert body["max_tokens"] == CUT_OFF_TOKENS
            cut = _response('{"verdict": "dig')
            cut["choices"][0]["finish_reason"] = "length"
            return cut
        if behaviour is EngineBehaviour.BAD_CONFIG:
            return _response(
                json.dumps(VALID_JSON)
            )  # the engine would answer; the adapter must refuse
        return _response("unused")


def _openai_factory(script: EngineScript) -> OpenAIAgent:
    if script.behaviour is EngineBehaviour.BUDGET_EXHAUSTED:
        raise UnsupportedScript("a chat-completions endpoint enforces no spending cap of its own")
    client = LLMClient(
        base_url="http://127.0.0.1:9/v1",
        model="conformance-model",
        post=ScriptedTransport(script),
    )
    return OpenAIAgent(client, clock=_fixed_clock)


class TestOpenAICompatConformance(AgentConformance):
    """The ``ask``-port conformance suite against ``OpenAIAgent`` over a fake transport."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _openai_factory
