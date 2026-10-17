"""Offline Codex and opencode adapters; no actual model requests."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent, parse_events
from ppma.hyper_agent.ports import AskBudget, AskRequest, PermanentInferenceError, TextShape


def _request() -> AskRequest:
    return AskRequest(
        task="unit",
        instructions="test instructions",
        question="Reply with OK.",
        shape=TextShape(),
        budget=AskBudget(max_seconds=3),
    )


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_agent_uses_stdin_not_argv_and_scrubs_owner_token(
    kind: Literal["codex", "opencode"], monkeypatch: pytest.MonkeyPatch
) -> None:
    events = (
        [{"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
         {"type": "turn.completed"}]
        if kind == "codex"
        else [{"type": "text", "part": {"type": "text", "text": "OK"}}]
    )
    invocations: list[Invocation] = []

    async def fake_runner(call: Invocation) -> CompletedRun:
        invocations.append(call)
        return CompletedRun(0, ("\n".join(json.dumps(e) for e in events)).encode(), b"")

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(Path.home() / ".config" / "ppma",),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "secret-must-not-reach-adapter")
    answer = await agent.ask(_request())
    assert answer.text == "OK"
    assert answer.provenance.adapter == kind
    assert len(invocations) == 1
    invocation = invocations[0]
    assert "test instructions" in invocation.stdin.decode()
    assert "test instructions" not in " ".join(invocation.argv)
    assert "PPMA_OWNER_TOKEN" not in invocation.env
    assert ("exec" if kind == "codex" else "run") in invocation.argv
    assert invocation.timeout == 3


@pytest.mark.parametrize("kind", ["codex", "opencode"])
def test_cli_empty_or_invalid_events_fail_closed(
    kind: Literal["codex", "opencode"]
) -> None:
    with pytest.raises(PermanentInferenceError):
        parse_events(kind, b'{"type":"tool"}\n')
    with pytest.raises(PermanentInferenceError):
        parse_events(kind, b"not-json")
