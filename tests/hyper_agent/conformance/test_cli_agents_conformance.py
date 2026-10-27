"""``AgentConformance`` for ``CliAgent`` (codex and opencode) over a fake runner (#161).

The CLI is never started: the injected ``run`` seam emits the JSONL event stream each CLI would
print, so every :class:`EngineScript` maps onto a real CLI outcome — a text answer, a shape
re-ask, a timeout that the adapter classifies as transient, or a slow turn that outlives
``AskBudget.max_seconds``.

Skipped, each with its reason: HTTP statuses and a dropped connection (a local child process has
neither; a non-zero exit is a permanent ``ProviderUnavailableError``), the engine-reported spend
cap (neither CLI reports one — a hard ceiling is refused before egress, #157) and the output
limit (neither CLI takes an output-token cap).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any, Literal

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.ports import AnswerShapeError, JsonShape
from tests.hyper_agent.conformance.kit import (
    INVALID_JSON,
    SCHEMA,
    VALID_JSON,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
    _request,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
Kind = Literal["codex", "opencode"]

UNSUPPORTED = {
    EngineBehaviour.HTTP_STATUS: "the CLI is a local subprocess; it has no HTTP status",
    EngineBehaviour.CONNECTION_DROPPED: (
        "the CLI holds no connection; a non-zero exit is a permanent ProviderUnavailableError"
    ),
    EngineBehaviour.BUDGET_EXHAUSTED: (
        "neither CLI reports a spend cap; a hard ceiling is refused before egress (#157)"
    ),
    EngineBehaviour.CUT_OFF_TWICE: "neither CLI takes an output-token cap",
}


def _streamed(call: Invocation, text: str, *, kind: Kind) -> CompletedRun:
    """Emit the JSONL events each CLI prints for one assistant message."""
    events: list[dict[str, Any]] = (
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
        ]
        if kind == "codex"
        else [{"type": "text", "part": {"type": "text", "text": text}}]
    )
    assert call.stdout_line is not None
    for event in events:
        call.stdout_line(json.dumps(event).encode())
    return CompletedRun(0, b"", b"")


class ScriptedRunner:
    """The injected ``run`` seam: one CLI turn (or failure) per invocation."""

    def __init__(self, script: EngineScript, kind: Kind) -> None:
        self._script = script
        self._kind = kind
        self.calls = 0

    async def __call__(self, call: Invocation) -> CompletedRun:
        self.calls += 1
        behaviour = self._script.behaviour
        if behaviour is EngineBehaviour.OK_JSON:
            return _streamed(call, json.dumps(self._script.value), kind=self._kind)
        if behaviour in (EngineBehaviour.OK_TEXT, EngineBehaviour.OK_OPTION):
            return _streamed(call, self._script.value, kind=self._kind)
        if behaviour is EngineBehaviour.INVALID_THEN_VALID:
            answer = self._script.bad if self.calls == 1 else self._script.good
            return _streamed(call, json.dumps(answer), kind=self._kind)
        if behaviour is EngineBehaviour.INVALID_TWICE:
            return _streamed(call, json.dumps(self._script.bad), kind=self._kind)
        if behaviour is EngineBehaviour.TIMEOUT:
            raise TimeoutError("conformance: the CLI timed out")
        if behaviour is EngineBehaviour.SLOW:
            seconds = self._script.seconds
            if seconds is not None and call.timeout < seconds:
                raise TimeoutError("conformance: the CLI exceeded the ask budget")
            return _streamed(call, "late", kind=self._kind)
        if behaviour is EngineBehaviour.BAD_CONFIG:
            # The engine would answer; the adapter must refuse the request itself.
            return _streamed(call, "the request should never have been sent", kind=self._kind)
        if behaviour is EngineBehaviour.TRANSIENT_THEN_VALID:
            if self.calls == 1:
                raise TimeoutError("conformance: the CLI timed out")
            return _streamed(call, json.dumps(self._script.good), kind=self._kind)
        raise UnsupportedScript(UNSUPPORTED[behaviour])


def _cli_factory(kind: Kind) -> ScriptedAgentFactory:
    """One factory per CLI kind; the runner records how often it was asked."""

    def build(script: EngineScript) -> CliAgent:
        if script.behaviour in UNSUPPORTED:
            raise UnsupportedScript(UNSUPPORTED[script.behaviour])
        return CliAgent(
            kind,
            clock=lambda: FIXED_TIME,
            hidden=(),
            run=ScriptedRunner(script, kind),
            sandbox=lambda argv, hidden, *, environ: tuple(argv),
        )

    return build


def _counting_cli(kind: Kind, script: EngineScript) -> tuple[CliAgent, ScriptedRunner]:
    """A ``CliAgent`` whose seam is kept, so a test can count the CLI turns it really ran."""
    runner = ScriptedRunner(script, kind)
    agent = CliAgent(
        kind,
        clock=lambda: FIXED_TIME,
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    return agent, runner


@pytest.mark.parametrize("kind", ["codex", "opencode"])
def test_a_repaired_answer_is_exactly_two_cli_turns(kind: Kind) -> None:
    """R2 (``calls == 2``) is checked on the seam, not on the adapter's own count (#1722 F1)."""
    agent, runner = _counting_cli(kind, EngineScript.invalid_then_valid(INVALID_JSON, VALID_JSON))
    answer = asyncio.run(agent.ask(_request(JsonShape(SCHEMA))))
    assert answer.json == VALID_JSON
    assert answer.calls == 2
    assert runner.calls == 2


@pytest.mark.parametrize("kind", ["codex", "opencode"])
def test_a_twice_invalid_answer_stops_after_two_cli_turns(kind: Kind) -> None:
    """The second invalid answer is permanent: no third turn, and no answer is returned."""
    agent, runner = _counting_cli(kind, EngineScript.invalid_twice(INVALID_JSON))
    with pytest.raises(AnswerShapeError):
        asyncio.run(agent.ask(_request(JsonShape(SCHEMA))))
    assert runner.calls == 2


class TestCodexConformance(AgentConformance):
    """The ``ask``-port conformance suite against the codex ``CliAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _cli_factory("codex")


class TestOpencodeConformance(AgentConformance):
    """The ``ask``-port conformance suite against the opencode ``CliAgent``."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _cli_factory("opencode")
