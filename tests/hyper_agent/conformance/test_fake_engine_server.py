"""Black-box HTTP conformance through the real stdlib OpenAI transport (#161).

This complements the injected-transport kit: actual loopback sockets exercise the
HTTP boundary, connection failures and deadlines without calling a real model.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.ports import AnswerShapeError, AskBudget, AskRequest, JsonShape, Task
from tests.hyper_agent.conformance.fake_engine_server import EngineReply, FakeEngineServer
from tests.hyper_agent.conformance.kit import (
    CUT_OFF_TOKENS,
    INVALID_JSON,
    SCHEMA,
    VALID_JSON,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _json(value: Any) -> EngineReply:
    return EngineReply(content=json.dumps(value))


def _steps(script: EngineScript) -> tuple[EngineReply, ...]:
    kind = script.behaviour
    if kind is EngineBehaviour.OK_JSON:
        return (_json(script.value),)
    if kind is EngineBehaviour.OK_TEXT:
        answer = EngineReply(content=script.value)
        return (answer, answer)  # R4 asks twice on the same adapter.
    if kind is EngineBehaviour.OK_OPTION:
        return (EngineReply(content=script.value),)
    if kind is EngineBehaviour.INVALID_THEN_VALID:
        return (_json(script.bad), _json(script.good))
    if kind is EngineBehaviour.INVALID_TWICE:
        return (_json(script.bad), _json(script.bad))
    if kind is EngineBehaviour.HTTP_STATUS:
        assert script.status is not None
        return (EngineReply(status=script.status),)
    if kind is EngineBehaviour.CONNECTION_DROPPED:
        return (EngineReply(disconnect=True),)
    if kind is EngineBehaviour.SLOW:
        assert script.seconds is not None
        return (EngineReply(content="late", delay=script.seconds),)
    if kind is EngineBehaviour.BAD_CONFIG:
        return (_json(VALID_JSON),)
    if kind is EngineBehaviour.TRANSIENT_THEN_VALID:
        return (EngineReply(status=503), _json(script.good))
    if kind is EngineBehaviour.CUT_OFF_TWICE:
        cut = EngineReply(content='{"verdict": "dig', finish_reason="length")
        return (cut, cut)
    if kind is EngineBehaviour.TIMEOUT:
        raise UnsupportedScript("an unconditional timeout needs a caller-specified short budget")
    if kind is EngineBehaviour.BUDGET_EXHAUSTED:
        raise UnsupportedScript("the HTTP chat endpoint does not enforce monetary caps")
    raise AssertionError(f"unhandled engine behaviour: {kind}")


@pytest.fixture
def socket_factory() -> Iterator[tuple[ScriptedAgentFactory, list[FakeEngineServer]]]:
    """Create one isolated ephemeral listener per scripted adapter, then close every listener."""
    servers: list[FakeEngineServer] = []

    def build(script: EngineScript) -> OpenAIAgent:
        replies = _steps(script)  # Do not open a socket for an unsupported script.
        server = FakeEngineServer()
        servers.append(server)
        server.enqueue(*replies)
        return OpenAIAgent(
            LLMClient(base_url=server.base_url, model="fake-engine"), clock=_fixed_clock
        )

    try:
        yield build, servers
    finally:
        for server in reversed(servers):
            server.close()


class TestOpenAISocketConformance(AgentConformance):
    """The full adapter conformance contract, through a real local HTTP server."""

    @pytest.fixture
    def agent_factory(
        self, socket_factory: tuple[ScriptedAgentFactory, list[FakeEngineServer]]
    ) -> ScriptedAgentFactory:
        return socket_factory[0]


def _post(url: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        url,
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def test_typed_decision_and_invalid_option_fail_closed() -> None:
    """The fake engine supports typed decisions, without claiming they are calibrated."""
    with FakeEngineServer() as server:
        server.enqueue(EngineReply(option="ignore"), EngineReply(option="not-offered"))
        url = f"{server.base_url}/decide"
        request = {"question": "Should we attend?", "options": ["attend", "ignore"]}
        status, result = _post(url, request)
        assert status == 200
        assert result["option"] == "ignore"
        assert result["calibrated"] is False
        assert result["model"] == "fake-engine"
        status, result = _post(url, request)
        assert status == 422
        assert result["error"] == "invalid test options"
        assert [path for path, _ in server.requests] == ["/v1/decide", "/v1/decide"]


def test_unexpected_calls_return_503_not_a_silent_success() -> None:
    """After one scripted answer the next physical engine request must fail closed."""
    with FakeEngineServer() as server:
        server.enqueue(_json(VALID_JSON))
        url = f"{server.base_url}/chat/completions"
        status, response = _post(url, {"model": "fake-engine", "messages": []})
        assert status == 200 and response["id"] == "fake-completion"
        assert response["usage"] == {"prompt_tokens": 3, "completion_tokens": 5}
        status, _ = _post(url, {"model": "fake-engine", "messages": []})
        assert status == 503
        assert len(server.requests) == 2


def test_two_bad_answers_make_exactly_two_physical_http_calls(
    socket_factory: tuple[ScriptedAgentFactory, list[FakeEngineServer]],
) -> None:
    """R2 checks error type; this regression also checks real provider-attempt count."""
    factory, servers = socket_factory
    agent = factory(EngineScript.invalid_twice(INVALID_JSON))
    request = AskRequest(
        task=Task.INGEST_GATE,
        instructions="offline",
        question="classify",
        shape=JsonShape(SCHEMA),
        budget=AskBudget(max_tokens=CUT_OFF_TOKENS),
    )
    with pytest.raises(AnswerShapeError):
        asyncio.run(agent.ask(request))
    assert len(servers[-1].requests) == 2
    assert all(path == "/v1/chat/completions" for path, _ in servers[-1].requests)
