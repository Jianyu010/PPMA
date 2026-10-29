"""Verify truthful physical-call counts for adapters in the shared conformance kit.

The generic kit checks ``AskAnswer.calls == 2`` on a successful shape repair,
but a dishonest adapter could claim two calls while making more or fewer
physical requests. These assertions observe the injected transport/runner
rather than the returned answer. No provider, CLI executable or network is used.
"""

from __future__ import annotations

import asyncio

import pytest

from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.ports import Agent, AnswerShapeError, JsonShape
from tests.hyper_agent.conformance.kit import (
    INVALID_JSON,
    SCHEMA,
    VALID_JSON,
    EngineScript,
    _request,
)
from tests.hyper_agent.conformance.test_claude_code_conformance import (
    ENV,
    ScriptedRunner,
)
from tests.hyper_agent.conformance.test_claude_code_conformance import (
    _fixed_clock as cli_clock,
)
from tests.hyper_agent.conformance.test_openai_compat_conformance import (
    ScriptedTransport,
)
from tests.hyper_agent.conformance.test_openai_compat_conformance import (
    _fixed_clock as http_clock,
)


@pytest.mark.parametrize("adapter", ["openai", "claude-code"])
@pytest.mark.parametrize("twice_invalid", [False, True], ids=["repaired", "terminal"])
def test_one_shape_reask_is_exactly_two_physical_calls(adapter: str, twice_invalid: bool) -> None:
    """Neither success nor terminal schema failure may hide an extra invocation."""
    script = (
        EngineScript.invalid_twice(INVALID_JSON)
        if twice_invalid
        else EngineScript.invalid_then_valid(INVALID_JSON, VALID_JSON)
    )
    agent: Agent
    probe: ScriptedTransport | ScriptedRunner
    if adapter == "openai":
        probe = ScriptedTransport(script)
        agent = OpenAIAgent(
            LLMClient(
                base_url="http://127.0.0.1:9/v1",
                model="conformance-model",
                post=probe,
            ),
            clock=http_clock,
        )
    else:
        probe = ScriptedRunner(script)
        agent = ClaudeCodeAgent(clock=cli_clock, run=probe, environ=ENV, hidden=())

    if twice_invalid:
        with pytest.raises(AnswerShapeError) as caught:
            asyncio.run(agent.ask(_request(JsonShape(SCHEMA))))
        assert caught.value.calls == 2
        assert caught.value.usage is not None
        assert caught.value.usage.input_tokens >= 0
        assert caught.value.usage.output_tokens >= 0
    else:
        answer = asyncio.run(agent.ask(_request(JsonShape(SCHEMA))))
        assert answer.json == VALID_JSON
        assert answer.calls == 2

    assert probe._calls == 2, (
        f"{adapter}: a single allowed shape repair must make exactly two "
        "physical calls, regardless of the reported answer count"
    )
