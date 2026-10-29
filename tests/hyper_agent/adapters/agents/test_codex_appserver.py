"""Codex's app server as the transport of a live mission turn (#279).

Two halves. ``run_live_turn`` is exercised against a stand-in app server: a Python child that
speaks the protocol over stdio, answering ``initialize``, ``thread/start`` and ``turn/start`` and
completing a turn — the shapes come from ``codex app-server generate-json-schema``, and no test
starts the real CLI (invariant 12). ``CliAgent`` is exercised with an injected live runner: what
it sends (the prompt, effort, sandbox, the mailbox) and what it does with the answer.
"""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents import _codex_appserver as appserver
from ppma.hyper_agent.adapters.agents import cli_agents
from ppma.hyper_agent.adapters.agents._codex_appserver import (
    LiveAnswer,
    LiveTurn,
    run_live_turn,
)
from ppma.hyper_agent.adapters.agents._render import render_prompt
from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskBudget,
    AskRequest,
    JsonShape,
    TextShape,
    Usage,
)
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    PermanentInferenceError,
    ProviderUnavailableError,
)

NOW = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)

_JSONRPC = """
import json, sys

turns = 0

def send(message):
    sys.stdout.write(json.dumps(message) + "\\n")
    sys.stdout.flush()

def answer(ident, result):
    send({"id": ident, "result": result})

def turn_id():
    return "turn-%%d" %% turns

def complete(text):
    send({"method": "item/completed", "params": {"threadId": "th-1", "turnId": turn_id(),
          "completedAtMs": 0, "item": {"type": "agentMessage", "id": "item-%%d" %% turns,
          "text": text}}})
    send({"method": "thread/tokenUsage/updated", "params": {"threadId": "th-1",
          "turnId": turn_id(), "tokenUsage": {"last": LAST, "total": LAST}}})
    send({"method": "turn/completed", "params": {"threadId": "th-1",
          "turn": {"id": turn_id(), "status": "completed", "items": []}}})

LAST = {"inputTokens": 7, "cachedInputTokens": 2, "outputTokens": 3,
        "reasoningOutputTokens": 0, "totalTokens": 10}
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    ident = message.get("id")
    if method == "initialize":
        answer(ident, {})
    elif method == "thread/start":
        %(thread)s
    elif method == "turn/start":
        turns += 1
        started = {"id": turn_id(), "status": "inProgress", "items": []}
        answer(ident, {"turn": started})
        send({"method": "turn/started", "params": {"threadId": "th-1", "turn": started}})
        %(body)s
    elif method == "turn/steer":
        %(steer)s
"""

_ANSWERS_AT_ONCE = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": 'complete("the answer")',
    "steer": "pass",
}

# Answers only what the second input said: nothing is written before the steer arrives, so the
# test sees the mailbox's message travel the whole way into the turn.
_TAKES_A_STEER = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "pass",
    "steer": 'answer(ident, {"turnId": turn_id()})'
    '; complete(message["params"]["input"][0]["text"])',
}

# Refuses the steer the way a turn that already ended does, then completes the turn it ran; the
# further turn the session starts answers with the input that turn could not take.
_REFUSES_THE_STEER = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "if turns == 2:\n            complete(message['params']['input'][0]['text'])",
    "steer": 'send({"id": ident, "error": {"code": -32600, "message": "no active turn"}})'
    '; complete("the answer")',
}

# Enforces what the protocol requires of a steer: it names the turn it joins. A steer naming
# another turn — or none, which is what a client that reads the id too early sends — is refused.
_CHECKS_THE_STEER = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "if turns > 1:\n            complete(message['params']['input'][0]['text'])",
    "steer": (
        'expected = message["params"]["expectedTurnId"]\n'
        "        if expected != turn_id():\n"
        "            send({'id': ident, 'error': {'code': -32600, "
        "'message': 'no active turn ' + repr(expected)}})\n"
        "            complete('the answer')\n"
        "        else:\n"
        '            answer(ident, {"turnId": turn_id()})\n'
        '            complete(message["params"]["input"][0]["text"])'
    ),
}

_THE_TURN_FAILS = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "send({'method': 'turn/completed', 'params': {'threadId': 'th-1', 'turn': "
    "{'id': turn_id(), 'status': 'failed', 'items': [], "
    "'error': {'message': 'usage limit'}}}})",
    "steer": "pass",
}

# Says something it marks as preamble, then the answer: the preamble is not what the turn answered.
_SAYS_PREAMBLE_FIRST = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "send({'method': 'item/completed', 'params': {'threadId': 'th-1', "
    "'turnId': turn_id(), 'completedAtMs': 0, 'item': {'type': 'agentMessage', "
    "'id': 'item-0', 'text': 'looking into it', 'phase': 'commentary'}}}); "
    "complete('the answer')",
    "steer": "pass",
}

# An error the server says it will retry, then a turn that completes: not the turn's failure.
_RETRIES_AN_ERROR = _JSONRPC % {
    "thread": 'answer(ident, {"thread": {"id": "th-1"}})',
    "body": "send({'method': 'error', 'params': {'threadId': 'th-1', 'turnId': turn_id(), "
    "'willRetry': True, 'error': {'message': 'stream closed'}}}); complete('the answer')",
    "steer": "pass",
}

# Rejects the thread it was asked to open: the server's own refusal of the session's setup.
_REFUSES_THE_THREAD = _JSONRPC % {
    "thread": 'send({"id": ident, "error": {"code": -32000, "message": "unknown model gpt-9"}})',
    "body": "pass",
    "steer": "pass",
}


def _turn(script: str, inbox: LiveChannel, **overrides: Any) -> LiveTurn:
    argv = (sys.executable, "-c", script)
    values: dict[str, Any] = {
        "argv": argv,
        "prompt": "the prompt",
        "timeout": 60,
        "env": dict(os.environ),
        "cwd": Path.cwd(),
        "inbox": inbox,
    }
    values.update(overrides)
    return LiveTurn(**values)


@pytest.mark.anyio
async def test_a_turn_answers_and_reports_its_usage() -> None:
    inbox = LiveChannel()
    answer = await run_live_turn(_turn(_ANSWERS_AT_ONCE, inbox))

    assert answer.text == "the answer"
    assert answer.thread_id == "th-1"
    assert answer.turn_id == "turn-1"
    assert answer.usage.input_tokens == 7
    assert answer.usage.output_tokens == 3
    assert answer.usage.cache_read_tokens == 2
    assert inbox.closed, "the mailbox ends with the turn, before anything else could read it"


@pytest.mark.anyio
async def test_an_input_delivered_mid_turn_is_steered_into_it() -> None:
    inbox = LiveChannel()
    running = asyncio.create_task(run_live_turn(_turn(_TAKES_A_STEER, inbox)))
    await asyncio.sleep(0)  # let the session start and take its first read
    for _ in range(1000):
        if inbox.deliver("the build is green again"):
            break
        await asyncio.sleep(0.01)
    else:  # pragma: no cover - the stand-in never read its mailbox
        raise AssertionError("the session never waited for input")

    answer = await running

    assert answer.text == "the build is green again"
    assert answer.turn_id == "turn-1"


@pytest.mark.anyio
async def test_a_steer_the_turn_refuses_runs_as_the_next_turn() -> None:
    """A turn that already ended cannot take the steer, so the input runs as a further turn.

    The harness reported the input delivered the moment the mailbox handed it over, so the
    session owns it: dropping it would lose an instruction the Core believes ran (#279).
    """
    inbox = LiveChannel()
    running = asyncio.create_task(run_live_turn(_turn(_REFUSES_THE_STEER, inbox)))
    for _ in range(1000):
        if inbox.deliver("too late"):
            break
        await asyncio.sleep(0.01)

    answer = await running

    assert answer.text == "too late", "the input the first turn refused is what ran"
    assert answer.turn_id == "turn-2"


@pytest.mark.anyio
async def test_the_mailbox_ends_the_moment_the_turn_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delivery accepted after the turn ended would be dropped, so the mailbox ends with it.

    The pump waits in ``take()`` while the turn runs, so nothing stops a delivery in the window
    between ``turn/completed`` and the session's cleanup: it is accepted, the pump is cancelled
    holding it, and the session returns as if it had run (F8). The mailbox is therefore closed in
    the same step that sees the turn end — before the session decides whether it is over.
    """
    inbox = LiveChannel()
    deliveries: list[bool] = []
    settle = appserver._Pump.settle

    async def settle_after_a_delivery(pump: appserver._Pump) -> None:
        deliveries.append(inbox.deliver("handed over as the turn ended"))
        await settle(pump)

    monkeypatch.setattr(appserver._Pump, "settle", settle_after_a_delivery)

    answer = await run_live_turn(_turn(_ANSWERS_AT_ONCE, inbox))

    assert answer.text == "the answer"
    assert deliveries == [False], "the mailbox ends with the turn, not with the session"


@pytest.mark.anyio
async def test_a_failed_turn_is_a_provider_failure_that_names_its_reason() -> None:
    with pytest.raises(ProviderUnavailableError) as failed:
        await run_live_turn(_turn(_THE_TURN_FAILS, LiveChannel()))

    assert "usage limit" in str(failed.value)
    assert failed.value.reason == "usage limit"


@pytest.mark.anyio
async def test_a_child_that_stops_before_the_turn_completes_is_a_provider_failure() -> None:
    with pytest.raises(ProviderUnavailableError):
        await run_live_turn(_turn("import sys; sys.exit(3)", LiveChannel()))


@pytest.mark.anyio
async def test_a_replayed_input_runs_before_anything_new_arrives() -> None:
    inbox = LiveChannel()
    answer = await run_live_turn(
        _turn(_TAKES_A_STEER, inbox, replay=("what the failed session took",))
    )

    assert answer.text == "what the failed session took"


@pytest.mark.anyio
async def test_a_replayed_input_is_steered_into_the_turn_the_prompt_started() -> None:
    """The pump starts before the first turn is named, so it has to wait for the turn's id.

    A steer names the turn it joins (``expectedTurnId``); one sent before ``turn/start`` answered
    names no turn at all, and a server refuses it — the replay would then run as a second turn
    and the prompt's answer be thrown away.
    """
    answer = await run_live_turn(
        _turn(_CHECKS_THE_STEER, LiveChannel(), replay=("what the failed session took",))
    )

    assert answer.text == "what the failed session took"
    assert answer.turn_id == "turn-1", "the replay joined the prompt's turn, not a second one"


@pytest.mark.anyio
async def test_a_message_marked_as_preamble_is_not_the_answer() -> None:
    """Codex marks mid-turn narration as ``commentary``; the turn's answer comes after it."""
    answer = await run_live_turn(_turn(_SAYS_PREAMBLE_FIRST, LiveChannel()))

    assert answer.text == "the answer"


@pytest.mark.anyio
async def test_an_error_the_server_will_retry_is_not_the_turns_failure() -> None:
    answer = await run_live_turn(_turn(_RETRIES_AN_ERROR, LiveChannel()))

    assert answer.text == "the answer"


@pytest.mark.anyio
async def test_a_server_that_refuses_the_setup_is_a_provider_failure_that_names_its_reason() -> (
    None
):
    """An error response to ``thread/start`` is the provider's refusal, not a client exception."""
    with pytest.raises(ProviderUnavailableError) as failed:
        await run_live_turn(_turn(_REFUSES_THE_THREAD, LiveChannel()))

    assert "unknown model gpt-9" in str(failed.value)
    assert failed.value.reason == "unknown model gpt-9"


@pytest.mark.anyio
async def test_an_answer_past_the_size_cap_fails_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live path bounds an answer like every other CLI adapter: it never returns more."""
    monkeypatch.setattr(appserver, "MAX_ANSWER_CHARS", 5)

    with pytest.raises(PermanentInferenceError):
        await run_live_turn(_turn(_ANSWERS_AT_ONCE, LiveChannel()))


class _RecordingLive:
    """A live runner that records what the agent sent and answers with fixed text."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.turns: list[LiveTurn] = []

    async def __call__(self, turn: LiveTurn) -> LiveAnswer:
        self.turns.append(turn)
        return LiveAnswer(text=self.text, usage=Usage(), thread_id="th-1", turn_id="turn-1")


def _agent(runner: _RecordingLive, workspace: Path) -> CliAgent:
    return CliAgent(
        "codex",
        clock=lambda: NOW,
        hidden=(),
        model="gpt-5",
        cwd=workspace,
        workspace=True,
        sandbox=lambda argv, hidden, environ: argv,
        live_run=runner,
    )


def _request(inbox: LiveChannel, *, effort: str | None = None) -> AskRequest:
    return AskRequest(
        task="mission.run",
        instructions="work in the workspace",
        question="do the task",
        shape=TextShape(),
        budget=AskBudget(effort=effort),  # type: ignore[arg-type]
        live=inbox,
    )


@pytest.mark.anyio
async def test_the_agent_runs_a_live_ask_on_the_app_server(tmp_path: Path) -> None:
    runner = _RecordingLive("the answer")
    agent = _agent(runner, tmp_path)
    inbox = LiveChannel()

    answer = await agent.ask(_request(inbox, effort="high"))

    assert answer.text == "the answer"
    turn = runner.turns[0]
    assert turn.argv[1:] == ("app-server", "--listen", "stdio://")
    assert turn.prompt.startswith("work in the workspace")
    assert turn.model == "gpt-5"
    assert turn.effort == "high"
    assert turn.sandbox == "workspace-write"
    assert turn.cwd == tmp_path
    assert turn.inbox is inbox


@pytest.mark.anyio
async def test_a_shape_failure_re_asks_without_replaying_what_already_ran(
    tmp_path: Path,
) -> None:
    runner = _RecordingLive("not json")
    agent = _agent(runner, tmp_path)
    inbox = LiveChannel()

    with pytest.raises(AnswerShapeError):
        await agent.ask(
            AskRequest(
                task="mission.run",
                instructions="work",
                question="do",
                shape=JsonShape(schema={"type": "object"}),
                live=inbox,
            )
        )

    assert len(runner.turns) == 2, "a broken answer is re-asked once"
    assert runner.turns[1].replay == ()
    assert "PREVIOUS ANSWER" in runner.turns[1].prompt


@pytest.mark.anyio
async def test_a_re_ask_past_the_input_limit_fails_it_before_it_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The correction is part of the turn's input: it is measured with the prompt, not alone."""
    runner = _RecordingLive("not json")
    agent = _agent(runner, tmp_path)
    request = AskRequest(
        task="mission.run",
        instructions="work",
        question="do",
        shape=JsonShape(schema={"type": "object"}),
        live=LiveChannel(),
    )
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", len(render_prompt(request)))

    with pytest.raises(BudgetExhaustedError):
        await agent.ask(request)

    assert len(runner.turns) == 1, "the re-ask never reached the server"


@pytest.mark.anyio
async def test_an_opencode_ask_with_a_mailbox_still_runs_the_one_shot_cli(
    tmp_path: Path,
) -> None:
    """Only codex takes the app-server path: an opencode ask ignores the mailbox, as before."""
    calls: list[Any] = []

    async def run(invocation: Any) -> Any:
        calls.append(invocation)
        event = {"type": "text", "part": {"text": "the answer"}, "sessionID": "ses-1"}
        assert invocation.stdout_line is not None
        invocation.stdout_line(json.dumps(event).encode())
        return CompletedRun(0, b"", b"")

    agent = CliAgent(
        "opencode",
        clock=lambda: NOW,
        hidden=(),
        cwd=tmp_path,
        workspace=True,
        run=run,
        sandbox=lambda argv, hidden, environ: argv,
    )

    answer = await agent.ask(_request(LiveChannel()))

    assert answer.text == "the answer"
    assert calls[0].argv[:2] == ("opencode", "run"), "the one-shot CLI, not a session"
