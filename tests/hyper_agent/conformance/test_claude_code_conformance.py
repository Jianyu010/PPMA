"""``AgentConformance`` for ``ClaudeCodeAgent`` over a fake runner (the CLI is never started).

The existing ``run`` injection point maps every :class:`EngineScript` onto a CLI outcome: a JSON
result on stdout, a timeout, unparseable stdout, or a slow turn that trips the
``AskBudget.max_seconds`` timeout the adapter passes to the child. HTTP statuses and a dropped
connection have no CLI equivalent and are skipped: the child is a local process, and an
``OSError`` from it means it could not start (a permanent failure). Upstream API errors the CLI
itself reports (an ``is_error`` result) are not expressible here yet (PPMA#161).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from tests.hyper_agent.conformance.kit import (
    VALID_JSON,
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
ENV = {"PATH": "/usr/bin", "HOME": "/h"}


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _run(*, structured: Any | None = None, text: str = "") -> CompletedRun:
    document: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": text,
        "structured_output": structured,
        "session_id": "conformance-session",
        "total_cost_usd": 0.005,
        "usage": {"input_tokens": 10, "output_tokens": 7},
        "modelUsage": {"conformance-model": {}},
    }
    return CompletedRun(0, json.dumps(document).encode("utf-8"), b"")


def _budget_exhausted() -> CompletedRun:
    """The CLI's result when a single turn costs more than ``--max-budget-usd``."""
    document = {
        "type": "result",
        "subtype": "error_max_budget_usd",
        "is_error": True,
        "errors": ["Reached maximum budget ($0.05)"],
        "session_id": "conformance-session",
    }
    return CompletedRun(1, json.dumps(document).encode("utf-8"), b"")


class ScriptedRunner:
    """The injected ``run`` seam: one CLI result (or failure) per invocation."""

    def __init__(self, script: EngineScript) -> None:
        self._script = script
        self._calls = 0

    async def __call__(self, invocation: Invocation) -> CompletedRun:
        self._calls += 1
        behaviour = self._script.behaviour
        if behaviour is EngineBehaviour.OK_JSON:
            return _run(structured=self._script.value)
        if behaviour in (EngineBehaviour.OK_TEXT, EngineBehaviour.OK_OPTION):
            return _run(text=self._script.value)
        if behaviour is EngineBehaviour.INVALID_THEN_VALID:
            if self._calls == 1:
                return _run(structured=self._script.bad)
            return _run(structured=self._script.good)
        if behaviour is EngineBehaviour.INVALID_TWICE:
            return _run(structured=self._script.bad)
        if behaviour is EngineBehaviour.TIMEOUT:
            raise TimeoutError("conformance: the CLI timed out")
        if behaviour is EngineBehaviour.SLOW:
            seconds = self._script.seconds
            if seconds is not None and invocation.timeout < seconds:
                raise TimeoutError("conformance: the CLI exceeded the budget")
            return _run(text="late")
        if behaviour is EngineBehaviour.BAD_CONFIG:
            # The engine would answer; the adapter must refuse the request itself.
            return _run(structured=VALID_JSON)
        if behaviour is EngineBehaviour.BUDGET_EXHAUSTED:
            return _budget_exhausted()
        if behaviour is EngineBehaviour.TRANSIENT_THEN_VALID:
            if self._calls == 1:
                raise TimeoutError("conformance: the CLI timed out")
            return _run(structured=self._script.good)
        return _run(text="unused")


def _claude_factory(script: EngineScript) -> ClaudeCodeAgent:
    if script.behaviour is EngineBehaviour.HTTP_STATUS:
        raise UnsupportedScript("Claude Code runs a local subprocess; it has no HTTP status")
    if script.behaviour is EngineBehaviour.CONNECTION_DROPPED:
        raise UnsupportedScript("Claude Code runs a local subprocess; it holds no connection")
    if script.behaviour is EngineBehaviour.CUT_OFF_TWICE:
        raise UnsupportedScript("the Claude Code CLI takes no output-token cap")
    return ClaudeCodeAgent(clock=_fixed_clock, run=ScriptedRunner(script), environ=ENV, hidden=())


class TestClaudeCodeConformance(AgentConformance):
    """The ``ask``-port conformance suite against ``ClaudeCodeAgent`` over a fake runner."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _claude_factory
