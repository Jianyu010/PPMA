"""The shared south-port kit also covers native local transport; no socket opens (ADR-0052)."""

import json
import urllib.error

import httpx
import pytest

from ppma.hyper_agent.adapters.agents.ollama_client import OllamaClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from tests.hyper_agent.conformance.kit import (
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)
from tests.hyper_agent.conformance.test_openai_compat_conformance import (
    ScriptedTransport,
    _fixed_clock,
)


def _factory(script: EngineScript) -> OpenAIAgent:
    if script.behaviour is EngineBehaviour.BUDGET_EXHAUSTED:
        raise UnsupportedScript("native Ollama has no enforceable monetary ceiling")
    probe = ScriptedTransport(script)

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        translated = dict(body)
        if "num_predict" in body["options"]:
            translated["max_tokens"] = body["options"]["num_predict"]
        try:
            payload = probe(
                str(request.url),
                dict(request.headers),
                translated,
                request.extensions["timeout"]["read"],
            )
        except urllib.error.HTTPError as exc:
            return httpx.Response(exc.code)
        choice = payload["choices"][0]
        final = {
            "model": payload["model"],
            "message": choice["message"],
            "done": True,
            "done_reason": choice.get("finish_reason", "stop"),
            "prompt_eval_count": payload["usage"]["prompt_tokens"],
            "eval_count": payload["usage"]["completion_tokens"],
            "eval_duration": 1_000_000,
        }
        return httpx.Response(200, content=json.dumps(final).encode() + b"\n")

    return OpenAIAgent(
        OllamaClient(
            base_url="http://127.0.0.1:9",
            model="conformance-model",
            context_tokens=4096,
            transport=httpx.MockTransport(respond),
        ),
        clock=_fixed_clock,
    )


class TestOllamaConformance(AgentConformance):
    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _factory
