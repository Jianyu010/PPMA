"""Live input for ``ClaudeCodeAgent``: one streaming session, more than the first prompt (#279).

The CLI's ``--input-format stream-json`` keeps the session's input open: a user message written
while a turn runs is folded into that turn (or run as the next one), and the ``result`` names the
user message it answers. The agent therefore ends the ask on the result that answers the newest
message it wrote, never on an earlier one: an input that has not run yet keeps the session open.
No test starts the real CLI (invariant 12); the injected runner speaks the same JSON lines.
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, LiveInvocation
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel
from ppma.hyper_agent.ports import AskBudget, AskRequest, ContextBlock, JsonShape, TextShape

NOW = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
ENV = {"PATH": "/usr/bin", "HOME": "/h"}


def _clock() -> datetime:
    return NOW


def _result(text: str, uuid: str | None) -> bytes:
    document: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": text,
        "session_id": "sess-1",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    if uuid is not None:
        document["user_message_uuid"] = uuid
    return json.dumps(document).encode("utf-8")


def _text(message: bytes) -> str:
    document = json.loads(message)
    return str(document["message"]["content"][0]["text"])


def _uuid(message: bytes) -> str | None:
    document = json.loads(message)
    ident = document.get("uuid")
    return ident if isinstance(ident, str) else None


class FakeLiveRunner:
    """The CLI's streaming loop: the turn answers the message it was running for, then the next."""

    def __init__(self, *, follow_up: bool = True, name_the_message: bool = True) -> None:
        self.follow_up = follow_up
        self.name_the_message = name_the_message
        self.calls: list[LiveInvocation] = []
        self.waiting = asyncio.Event()
        self.written: list[str] = []
        self.kept_open: list[bool] = []

    def _named(self, message: bytes) -> str | None:
        return _uuid(message) if self.name_the_message else None

    async def __call__(self, call: LiveInvocation) -> CompletedRun:
        self.calls.append(call)
        self.written.append(_text(call.message))
        if not self.follow_up:
            call.on_line(_result("first turn", self._named(call.message)))
            return CompletedRun(0, b"", b"")

        self.waiting.set()
        text = await call.inbox.take()
        assert text is not None, "the test delivered a message"
        second = call.encode(text)
        self.written.append(_text(second))
        # The turn that was already running when the input arrived answers the first message;
        # the session must stay open, since the second one has not run yet.
        self.kept_open.append(call.on_line(_result("first turn", self._named(call.message))))
        self.kept_open.append(call.on_line(_result("second turn", self._named(second))))
        return CompletedRun(0, b"", b"")


def _agent(runner: Any) -> ClaudeCodeAgent:
    return ClaudeCodeAgent(
        clock=_clock,
        hidden=(),
        environ=ENV,
        run_live=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )


class _ShapeFailingRunner:
    """A live ask whose first answer is not JSON, so the adapter re-asks once.

    Each turn's answer is derived from the user message it answers, so an answer that comes from
    a replayed input is visible in the parsed result. The mailbox is read the way the runner's
    pump reads it: whatever is waiting, then the results in the order the messages were written.
    """

    def __init__(self) -> None:
        self.calls: list[LiveInvocation] = []
        self.waiting = asyncio.Event()

    @staticmethod
    def _answer(text: str, first_session: bool) -> str:
        if "### PREVIOUS ANSWER" in text:
            return '{"verdict": "noise"}'
        if text.strip() == "the build is green again":
            # The first session's last turn misses the shape, which is what asks for a re-ask;
            # run again in the re-ask it would be a well-formed answer, so an answer taken from
            # the replayed turn is visible as "stale" rather than as a shape failure.
            return "not json either" if first_session else '{"verdict": "stale"}'
        return "not json"

    async def __call__(self, call: LiveInvocation) -> CompletedRun:
        self.calls.append(call)
        first_session = len(self.calls) == 1
        self.waiting.set()
        written = [call.message, *(call.encode(text) for text in call.replay)]
        # The test delivers its input during the first session; a session that is asked again
        # for an answer is not where this test puts one, so it does not wait for one.
        if first_session:
            arrived = await call.inbox.take()
            assert arrived is not None, "the test delivered a message"
            written.append(call.encode(arrived))
        for message in written:
            call.on_line(_result(self._answer(_text(message), first_session), _uuid(message)))
        return CompletedRun(0, b"", b"")


def _json_request(channel: LiveChannel | None) -> AskRequest:
    return AskRequest(
        task="mission.run",
        instructions="carry out the goal",
        question="Carry out the goal and report.",
        shape=JsonShape(
            {
                "type": "object",
                "properties": {"verdict": {"type": "string"}},
                "required": ["verdict"],
            }
        ),
        context=(ContextBlock("NOW", json.dumps(NOW.isoformat())),),
        budget=AskBudget(max_seconds=30.0),
        live=channel,
    )


def _request(channel: LiveChannel | None) -> AskRequest:
    return AskRequest(
        task="mission.run",
        instructions="carry out the goal",
        question="Carry out the goal and report.",
        shape=TextShape(),
        context=(ContextBlock("NOW", json.dumps(NOW.isoformat())),),
        budget=AskBudget(max_seconds=30.0),
        live=channel,
    )


@pytest.mark.anyio
async def test_a_streaming_session_answers_after_the_input_that_arrived_mid_turn() -> None:
    channel = LiveChannel()
    runner = FakeLiveRunner()
    agent = _agent(runner)
    running = asyncio.create_task(agent.ask(_request(channel)))
    await runner.waiting.wait()

    assert channel.deliver("the build is green again") is True
    answer = await running

    assert runner.written[0].startswith("carry out the goal"), "the first message is the prompt"
    assert runner.written[1] == "the build is green again", "the input is its own user message"
    assert runner.kept_open == [True, False], "an answer to the older message leaves ours to run"
    assert answer.text == "second turn", "the answer is the turn the new input ended"
    argv = list(runner.calls[0].argv)
    assert argv[argv.index("--input-format") + 1] == "stream-json"


@pytest.mark.anyio
async def test_a_retried_session_is_handed_the_input_the_failed_one_had_taken() -> None:
    """The mailbox outlives one attempt; input it already gave up must not be lost with it."""
    channel = LiveChannel()
    runner = FakeLiveRunner()
    running = asyncio.create_task(_agent(runner).ask(_request(channel)))
    await runner.waiting.wait()

    assert channel.deliver("the build is green again") is True
    await running

    retry = FakeLiveRunner(follow_up=False)
    await _agent(retry).ask(_request(channel))

    assert retry.calls[0].replay == ("the build is green again",)


@pytest.mark.anyio
async def test_a_shape_reask_does_not_rerun_input_the_first_session_answered() -> None:
    """A re-ask corrects an answer; the input that produced it already ran and must not again."""
    channel = LiveChannel()
    runner = _ShapeFailingRunner()
    running = asyncio.create_task(_agent(runner).ask(_json_request(channel)))
    await runner.waiting.wait()

    assert channel.deliver("the build is green again") is True

    answer = await running

    assert answer.json == {"verdict": "noise"}, "the re-ask's answer, not the replayed turn's"
    assert runner.calls[1].replay == (), "the input already ran in the session being corrected"


@pytest.mark.anyio
async def test_a_session_with_no_live_input_ends_at_its_first_answer() -> None:
    channel = LiveChannel()
    runner = FakeLiveRunner(follow_up=False)
    agent = _agent(runner)

    answer = await agent.ask(_request(channel))

    assert answer.text == "first turn"
    assert runner.waiting.is_set() is False, "the runner never waited for more input"
    assert runner.calls[0].inbox is channel


@pytest.mark.anyio
async def test_an_older_cli_result_without_a_message_id_still_ends_the_ask() -> None:
    """A CLI that does not name the message it answers cannot promise more is coming."""
    channel = LiveChannel()
    runner = FakeLiveRunner(follow_up=False, name_the_message=False)

    answer = await _agent(runner).ask(_request(channel))

    assert answer.text == "first turn"


@pytest.mark.anyio
async def test_a_result_naming_a_message_we_never_wrote_ends_the_ask() -> None:
    """An engine that answers under its own ids cannot promise more; the ask ends as before."""
    channel = LiveChannel()
    seen: list[bool] = []

    async def runner(call: LiveInvocation) -> CompletedRun:
        seen.append(call.on_line(_result("done", "engine-own-id")))
        return CompletedRun(0, b"", b"")

    answer = await _agent(runner).ask(_request(channel))

    assert seen == [False]
    assert answer.text == "done"


@pytest.mark.anyio
async def test_a_plain_ask_keeps_the_input_closed() -> None:
    """Without a mailbox the CLI reads its prompt once and closes, exactly as before."""
    seen: list[Any] = []

    class Runner:
        async def __call__(self, invocation: Any) -> CompletedRun:
            seen.append(invocation)
            return CompletedRun(0, _result("plain", None), b"")

    agent = ClaudeCodeAgent(
        clock=_clock,
        hidden=(),
        environ=ENV,
        run=Runner(),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    answer = await agent.ask(_request(None))

    (invocation,) = seen
    assert "--input-format" not in invocation.argv
    assert answer.text == "plain"
