"""``AgentConformance`` for ``ClaudeCodeAgent`` over a fake runner (the CLI is never started).

The existing ``run`` injection point maps every :class:`EngineScript` onto a CLI outcome: a JSON
result on stdout, a timeout, a reset connection, unparseable stdout, or a slow turn that trips the
``AskBudget.max_seconds`` timeout the adapter passes to the child. HTTP has no CLI equivalent and
is skipped.

``test_failure_classes`` is ``xfail(strict=True)``: a dropped connection arrives as ``OSError``,
which ``ClaudeCodeAgent`` classifies as *permanent*, while R3 says a dropped connection is
transient (a bare ``OSError`` is how a missing binary reaches the adapter). PPMA#161.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from tests.hyper_agent.conformance.kit import (
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    UnsupportedScript,
    check_failure_classes,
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
                return _run(text="not json")
            return _run(structured=self._script.good)
        if behaviour is EngineBehaviour.INVALID_TWICE:
            return _run(text="not json")
        if behaviour is EngineBehaviour.TIMEOUT:
            raise TimeoutError("conformance: the CLI timed out")
        if behaviour is EngineBehaviour.SLOW:
            seconds = self._script.seconds
            if seconds is not None and invocation.timeout < seconds:
                raise TimeoutError("conformance: the CLI exceeded the budget")
            return _run(text="late")
        if behaviour is EngineBehaviour.CONNECTION_DROPPED:
            raise ConnectionResetError("conformance: the CLI pipe broke")
        return _run(text="unused")


def _claude_factory(script: EngineScript) -> ClaudeCodeAgent:
    if script.behaviour is EngineBehaviour.HTTP_STATUS:
        raise UnsupportedScript("Claude Code runs a local subprocess; it has no HTTP status")
    return ClaudeCodeAgent(clock=_fixed_clock, run=ScriptedRunner(script), environ=ENV)


class TestClaudeCodeConformance(AgentConformance):
    """The ``ask``-port conformance suite against ``ClaudeCodeAgent`` over a fake runner."""

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        return _claude_factory

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "R3: a dropped connection (OSError) is classified permanent, not transient — PPMA#161"
        ),
    )
    def test_failure_classes(self, agent_factory: ScriptedAgentFactory) -> None:
        """R3, minus the known connection-classification gap (see the module docstring)."""
        check_failure_classes(agent_factory)
