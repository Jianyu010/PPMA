"""Codex's app server over stdio: turns that take input while they run (#279).

``codex exec`` takes one prompt and exits, so a mission on codex has no channel for input that
arrives while it runs: its dispatch declares nothing and the Core keeps the input for the
mission's next turn (ADR-0044 §6.2). Codex's app server exposes the running turn as an object
with an id, and ``turn/steer`` adds input to the turn that is still running, refusing when
``expectedTurnId`` is not the active turn. This module speaks that protocol over the child's
stdio: it opens a thread, asks for one turn, writes each input the mailbox hands over as a steer
on that turn, and ends the session on ``turn/completed`` — the last moment at which the session
could still have run the input it was given.

An input is taken from the mailbox before the server has agreed to it, and the harness reports it
delivered that moment, so the session owns it from then on. A steer the server refuses (the turn
ended first) or does not answer hands the text back to the session, which runs it as one further
turn on the same thread rather than dropping an instruction the Core believes ran.

The shapes are Codex's own, from ``codex app-server generate-json-schema``: the fields sent and
read below are the ones that schema requires. A request the server sends that this client does
not implement — an approval prompt — is answered as an error, which the server reads as a
refusal: a mission approves nothing on its own (invariant 4).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma.hyper_agent.adapters.agents._reason import stderr_reason
from ppma.hyper_agent.adapters.agents._subprocess import (
    EXIT_GRACE,
    MAX_STDOUT_LINE,
    spawn_cli,
    stop_tree,
)
from ppma.hyper_agent.ports import (
    ModelProvenance,
    PermanentInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.ask import LiveInputSource
from ppma.hyper_agent.ports.errors import ProviderUnavailableError

CLIENT_NAME = "ppma"
"""What this client calls itself in ``initialize``; the schema requires a name and a version."""

CLIENT_VERSION = "0"
"""The client version reported to the server. Nothing reads it back; it must be a string."""

REQUEST_SECONDS = 120.0
"""How long one protocol request may wait for its answer before the session counts as broken."""

ANSWER = "agentMessage"
"""The item type whose ``text`` is the turn's answer (Codex's ``ThreadItem`` variant)."""

COMMENTARY = "commentary"
"""The ``phase`` of an assistant message that is preamble: the turn may say more after it."""

MAX_ANSWER_CHARS = 1024 * 1024
"""One answer's size, the same cap every other CLI adapter puts on a mission's result."""

MAX_ANSWER_EVENTS = 100_000
"""How many items one turn may report before the session stops following it."""


@dataclass(frozen=True, slots=True)
class LiveTurn:
    """One app-server session asked for a mission, whose turns take input while they run.

    ``prompt`` is the ask's rendered body, sent as the first turn's user input; ``inbox`` is the
    mailbox the session reads while it works, taken from ``AskRequest.live``. ``replay`` is
    input a previous session of the same ask already took: the mailbox consumed it rather than
    leaving it queued, so this session has to run it too, before anything new arrives.
    """

    argv: tuple[str, ...]
    prompt: str
    timeout: float
    env: Mapping[str, str]
    cwd: Path
    inbox: LiveInputSource
    model: str | None = None
    effort: str | None = None
    sandbox: str = "workspace-write"
    replay: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LiveAnswer:
    """What one app-server session answered, with the thread and turn it ran in."""

    text: str
    usage: Usage
    thread_id: str
    turn_id: str

    def provenance(self, *, clock: Callable[[], datetime], model: str | None) -> ModelProvenance:
        """Who answered and when, naming the turn as the request id (invariant 9)."""
        return ModelProvenance(adapter="codex", model=model, at=clock(), request_id=self.turn_id)


LiveRunner = Callable[[LiveTurn], Awaitable[LiveAnswer]]


class _Refused(Exception):
    """The server answered a request with an error (a steer into a turn that already ended)."""


class _Ended(Exception):
    """The child stopped before the request it was serving was answered."""


@dataclass(slots=True)
class _Turn:
    """The turn the session is running now: what it said, what it cost, how it ended."""

    ident: str = ""
    answer: str | None = None
    usage: Usage | None = None
    failure: str | None = None
    items: int = 0
    done: asyncio.Event = field(default_factory=asyncio.Event)


class _Server:
    """The child's JSON-RPC channel: numbered requests, notifications, and its stdout loop."""

    def __init__(self, process: asyncio.subprocess.Process, inbox: LiveInputSource) -> None:
        self._process = process
        self._inbox = inbox
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next = 0
        self._write = asyncio.Lock()
        self._sends: set[asyncio.Task[None]] = set()
        self._finished: set[str] = set()
        self.stderr = bytearray()
        self.exited = asyncio.Event()
        self.opened = asyncio.Event()
        """Set once the running turn's id is known: a steer has to name the turn it joins."""
        self.thread_id = ""
        self.turn = _Turn()
        self.broken: str | None = None
        """A stream this client cannot follow (a malformed or oversized message), not a turn's."""

    async def send(self, message: Mapping[str, Any]) -> None:
        """Write one message as a line; writes are serialized, the mailbox pump shares the pipe."""
        assert self._process.stdin is not None
        data = json.dumps(dict(message)).encode("utf-8") + b"\n"
        async with self._write:
            self._process.stdin.write(data)
            await self._process.stdin.drain()

    async def request(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """Send one request and wait for its answer; a refusal raises ``_Refused``."""
        self._next += 1
        ident = self._next
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[ident] = future
        try:
            await self.send({"id": ident, "method": method, "params": dict(params)})
            return await asyncio.wait_for(future, REQUEST_SECONDS)
        finally:
            self._pending.pop(ident, None)

    async def read(self) -> None:
        """Route every line the child writes: answers to our requests, or a notification."""
        assert self._process.stdout is not None
        try:
            while True:
                line = await self._process.stdout.readline()
                if not line:
                    return
                self._message(line)
        except ValueError:
            # The line grew past the stream limit: the session cannot be followed any more.
            self.broken = "codex: app-server message exceeds the stream limit"
        except PermanentInferenceError as exc:
            self.broken = str(exc)
        finally:
            self.exited.set()
            # Nothing can run now, so the mailbox ends with the child: a delivery accepted
            # between here and the session's cleanup would otherwise be lost (F8).
            self._inbox.close()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(_Ended())

    def _message(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            message = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise PermanentInferenceError("codex: invalid app-server message") from None
        if not isinstance(message, dict):
            raise PermanentInferenceError("codex: invalid app-server message")
        method = message.get("method")
        ident = message.get("id")
        if isinstance(method, str):
            if ident is None:
                self._notification(method, message.get("params"))
            else:
                # A request from the server: an approval this client does not implement. The
                # error is its "no" — nothing here ever approves on the mission's behalf.
                not_supported = {"id": ident, "error": {"code": -32601, "message": "not supported"}}
                task = asyncio.get_running_loop().create_task(self._quiet_send(not_supported))
                self._sends.add(task)
                task.add_done_callback(self._sends.discard)
            return
        if ident is None:
            return
        future = self._pending.pop(ident, None) if isinstance(ident, int) else None
        if future is None or future.done():
            return
        error = message.get("error")
        if isinstance(error, dict):
            future.set_exception(_Refused(_reason_of(error)))
            return
        result = message.get("result")
        future.set_result(result if isinstance(result, dict) else {})

    async def _quiet_send(self, message: Mapping[str, Any]) -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, ValueError):
            await self.send(message)

    async def stop_sends(self) -> None:
        """End the replies still going out: nothing they say can change the session now."""
        for task in list(self._sends):
            task.cancel()
        if self._sends:
            await asyncio.gather(*self._sends, return_exceptions=True)

    def _current(self, turn_id: Any) -> _Turn | None:
        """The session's turn, or ``None`` when the event names one that is no longer running."""
        if isinstance(turn_id, str) and turn_id and self.turn.ident:
            return self.turn if turn_id == self.turn.ident else None
        return self.turn

    def _notification(self, method: str, params: Any) -> None:
        params = params if isinstance(params, dict) else {}
        if method == "turn/started":
            turn = self._current(_ident(params.get("turn")))
            if turn is not None:
                turn.ident = _ident(params.get("turn")) or turn.ident
            return
        if method == "item/completed":
            turn = self._current(params.get("turnId"))
            if turn is not None:
                self._item(turn, params.get("item"))
            return
        if method == "thread/tokenUsage/updated":
            turn = self._current(params.get("turnId"))
            if turn is not None:
                turn.usage = _usage(params.get("tokenUsage")) or turn.usage
            return
        if method == "error":
            # An error the server says it will retry is not the turn's failure; the turn that
            # ends still decides, through its own status.
            turn = self._current(params.get("turnId"))
            if turn is not None and not params.get("willRetry"):
                turn.failure = _reason_of(params.get("error")) or turn.failure
            return
        if method == "turn/completed":
            ended = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            ident = _ident(ended)
            stale = ident in self._finished or (bool(self.turn.ident) and ident != self.turn.ident)
            if ident and stale:
                return  # a completion for a turn that is no longer the session's
            if ident:
                self._finished.add(ident)
                self.turn.ident = ident
            if ended.get("status") == "failed":
                self.turn.failure = _reason_of(ended.get("error")) or "the turn failed"
            # The mailbox ends here, in the same step that sees the turn end: the last moment
            # the session could still have put an input into a turn. Closing it in the cleanup
            # instead leaves a window in which a delivery is accepted by the waiting pump and
            # then dropped when it is cancelled (F8).
            self._inbox.close()
            self.turn.done.set()

    def _item(self, turn: _Turn, item: Any) -> None:
        """Read one completed item: the turn's answer is the newest message that is not preamble."""
        turn.items += 1
        if turn.items > MAX_ANSWER_EVENTS:
            raise PermanentInferenceError("codex: the turn reported too many items")
        if not isinstance(item, dict) or item.get("type") != ANSWER:
            return
        text = item.get("text")
        if not isinstance(text, str):
            raise PermanentInferenceError("codex: malformed agent answer event")
        if len(text) > MAX_ANSWER_CHARS:
            raise PermanentInferenceError(
                f"codex: the answer is over the {MAX_ANSWER_CHARS:,}-character limit"
            )
        # A steer mid-turn lets the model say more, so the newest message is the turn's answer —
        # except one the server marks as commentary, which is preamble it may still add to.
        if item.get("phase") != COMMENTARY or turn.answer is None:
            turn.answer = text


class _Pump:
    """The mailbox reader of one session, and the input a turn could not take yet.

    A message is taken from the mailbox as soon as it can be steered, and the harness reports it
    delivered that moment (ADR-0044 §6.2). So a message the server will not put into the running
    turn is held here instead of dropped, and the session runs it as one further turn.
    """

    def __init__(self) -> None:
        self.held: list[str] = []
        self.inflight = 0
        self.reading = False
        self.crashed: BaseException | None = None
        self.done = asyncio.Event()
        self._changed = asyncio.Event()

    def _wake(self) -> None:
        self._changed.set()

    async def settle(self) -> None:
        """Wait until no steer is in flight: the pump is reading for input, or it has stopped."""
        while not self.done.is_set() and not (self.reading and not self.inflight):
            self._changed.clear()
            await self._changed.wait()


def _ident(value: Any) -> str:
    """The ``id`` of a ``Turn`` (or ``Thread``) the server named, or ``""``."""
    if not isinstance(value, dict):
        return ""
    ident = value.get("id")
    return ident if isinstance(ident, str) else ""


def _reason_of(value: Any) -> str:
    """The server's own words for a failure: a JSON-RPC error or a ``TurnError``."""
    if isinstance(value, dict):
        message = value.get("message")
        if isinstance(message, str):
            return message
    return ""


def _usage(raw: Any) -> Usage | None:
    """The turn's token counts, as ``thread/tokenUsage/updated`` reports them (``last``)."""
    if not isinstance(raw, dict):
        return None
    counts = raw.get("last") if isinstance(raw.get("last"), dict) else raw.get("total")
    if not isinstance(counts, dict):
        return None
    prompt = _token(counts.get("inputTokens"))
    answer = _token(counts.get("outputTokens"))
    if prompt is None or answer is None:
        return None
    return Usage(
        input_tokens=prompt,
        output_tokens=answer,
        cache_read_tokens=_token(counts.get("cachedInputTokens")),
    )


def _token(value: Any) -> int | None:
    """``value`` as a token count, or ``None`` when it is not one (``bool`` is not one)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _plus(total: Usage, more: Usage) -> Usage:
    """The token counts of every turn of one session, added up."""
    return Usage(
        input_tokens=total.input_tokens + more.input_tokens,
        output_tokens=total.output_tokens + more.output_tokens,
        cache_read_tokens=_summed(total.cache_read_tokens, more.cache_read_tokens),
    )


def _summed(left: int | None, right: int | None) -> int | None:
    """Two optional counts added: ``None`` when neither was reported."""
    if left is None and right is None:
        return None
    return (left or 0) + (right or 0)


async def run_live_turn(call: LiveTurn) -> LiveAnswer:
    """Run one codex session for a mission, taking the mailbox's input while its turns run.

    The prompt opens the first turn; each input the mailbox hands over is a ``turn/steer`` on the
    turn that is running, so the model sees it before it answers, and one the turn cannot take
    runs as one further turn on the same thread. The mailbox is closed the moment the session's
    last turn completes, because nothing after it could run: a delivery refused then is one the
    Core keeps for the mission's next turn (ADR-0044 §6.2) rather than one accepted for a turn
    that never comes.
    """
    process = await spawn_cli(call.argv, call.env, call.cwd, limit=MAX_STDOUT_LINE)
    server = _Server(process, call.inbox)
    reading = asyncio.create_task(server.read(), name="codex-app-server")
    errors = asyncio.create_task(_read_stderr(process, server), name="codex-app-server-errors")
    try:
        async with asyncio.timeout(call.timeout):
            try:
                await _handshake(server)
                await _open_thread(server, call)
                answer = await _session(server, call)
            except _Ended as exc:
                # The child stopped while a request was still waiting for its answer.
                raise _exited(server) from exc
            except _Refused as exc:
                # The server answered a request of the session's setup with an error of its own.
                raise _refused(str(exc)) from exc
        await _closed(process)
        return answer
    except TimeoutError:
        raise
    finally:
        call.inbox.close()
        await server.stop_sends()
        for task in (reading, errors):
            task.cancel()
        await asyncio.gather(reading, errors, return_exceptions=True)
        await _finish(process)


async def _handshake(server: _Server) -> None:
    """Introduce the client and open the thread this mission's turns run in."""
    await server.request(
        "initialize", {"clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION}}
    )
    await server.send({"method": "initialized"})


async def _open_thread(server: _Server, call: LiveTurn) -> None:
    """Open the ephemeral thread the mission's turns run in."""
    thread = await server.request(
        "thread/start",
        {
            "cwd": str(call.cwd),
            "sandbox": call.sandbox,
            "approvalPolicy": "never",
            "ephemeral": True,
            **({"model": call.model} if call.model else {}),
        },
    )
    server.thread_id = _ident(thread.get("thread"))
    if not server.thread_id:
        raise PermanentInferenceError("codex: app-server did not name a thread")


async def _session(server: _Server, call: LiveTurn) -> LiveAnswer:
    """Run the session's turns: the prompt's, then one for input a turn could not take.

    A turn that cannot take an input (it ended first, or the server never answered) hands that
    text back to the pump, and the session runs it as a further turn on the same thread: an input
    the mailbox accepted is one the engine runs, whatever turn it lands in.
    """
    pump = _Pump()
    pumping = asyncio.create_task(_pump(pump, call, server), name="codex-app-server-input")
    usage = Usage()
    inputs: tuple[str, ...] = (call.prompt,)
    try:
        while True:
            await _start_turn(server, inputs, call)
            await _ended(server)
            answer = _answer(server)
            usage = _plus(usage, answer.usage)
            await pump.settle()
            if pump.crashed is not None:
                raise pump.crashed
            if not pump.held:
                return LiveAnswer(
                    text=answer.text,
                    usage=usage,
                    thread_id=server.thread_id,
                    turn_id=answer.turn_id,
                )
            inputs = tuple(pump.held)
            pump.held.clear()
    finally:
        call.inbox.close()
        pumping.cancel()
        await asyncio.gather(pumping, return_exceptions=True)


async def _pump(pump: _Pump, call: LiveTurn, server: _Server) -> None:
    """Steer every input the mailbox hands over, holding the one the turn will not take."""
    todo = deque(call.replay)
    try:
        while todo:
            replayed = todo.popleft()
            if not await _steer(pump, server, replayed):
                pump.held.extend([replayed, *todo])
                return
        while True:
            pump.reading = True
            pump._wake()
            text = await call.inbox.take()
            pump.reading = False
            if text is None:
                return
            if not await _steer(pump, server, text):
                pump.held.append(text)
                return
    except (BrokenPipeError, ConnectionResetError, ValueError, _Ended):
        return  # the session ended first; whatever it answered is what the turn has
    except Exception as exc:  # a bug here must not pass as the turn's answer
        pump.crashed = exc
    finally:
        pump.done.set()
        pump._wake()


async def _steer(pump: _Pump, server: _Server, text: str) -> bool:
    """Add ``text`` to the running turn; ``False`` once the turn cannot take it."""
    pump.inflight += 1
    pump._wake()
    try:
        # A steer names the turn it joins, and the id only exists once ``turn/start`` answered:
        # the pump runs from before the first turn is started, so it waits for that here (F6).
        await server.opened.wait()
        ident = server.turn.ident
        if not ident:
            return False  # a turn the server did not name cannot be steered into
        await server.request(
            "turn/steer",
            {
                "threadId": server.thread_id,
                "expectedTurnId": ident,
                "input": [{"type": "text", "text": text}],
            },
        )
    except (_Refused, _Ended):
        return False
    except TimeoutError:
        # The server never said whether the turn took it. Running it again in a further turn is
        # the reading that cannot lose an instruction the mailbox has already handed over.
        return False
    finally:
        pump.inflight -= 1
        pump._wake()
    return True


async def _start_turn(server: _Server, inputs: tuple[str, ...], call: LiveTurn) -> None:
    """Start one turn whose user input is ``inputs``."""
    server.opened.clear()  # no steer may name the previous turn's id from here on
    server.turn = _Turn()
    started = await server.request(
        "turn/start",
        {
            "threadId": server.thread_id,
            "input": [{"type": "text", "text": text} for text in inputs],
            **({"effort": call.effort} if call.effort else {}),
        },
    )
    server.turn.ident = _ident(started.get("turn")) or server.turn.ident
    server.opened.set()


async def _ended(server: _Server) -> None:
    """Wait until the current turn completes or the child stops; whichever comes first decides."""
    completed = asyncio.create_task(server.turn.done.wait(), name="codex-turn-completed")
    exited = asyncio.create_task(server.exited.wait(), name="codex-app-server-exit")
    try:
        await asyncio.wait({completed, exited}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        completed.cancel()
        exited.cancel()


def _answer(server: _Server) -> LiveAnswer:
    """The turn's answer, or the failure that stands in for it."""
    turn = server.turn
    if server.broken is not None:
        raise PermanentInferenceError(server.broken)
    if turn.failure is not None:
        error = ProviderUnavailableError(f"codex: provider reported failure: {turn.failure}")
        error.reason = turn.failure
        raise error
    if not turn.done.is_set():
        raise _exited(server)
    if turn.answer is None:
        raise PermanentInferenceError("codex: no completed model answer")
    return LiveAnswer(
        text=turn.answer,
        usage=turn.usage or Usage(),
        thread_id=server.thread_id,
        turn_id=turn.ident,
    )


def _refused(reason: str) -> ProviderUnavailableError:
    """The server refused a setup request: its own words, as the provider being unavailable."""
    error = ProviderUnavailableError(
        "codex: app-server refused the session" + (f": {reason}" if reason else "")
    )
    error.reason = reason or None
    return error


def _exited(server: _Server) -> ProviderUnavailableError:
    """The child stopped before the turn ended: its last words say why, where it had any."""
    return ProviderUnavailableError(
        "codex: app-server exited before the turn completed"
        + (f": {_text(server.stderr)}" if server.stderr else "")
    )


def _text(raw: bytearray) -> str:
    """The tail of the child's stderr, as a redacted one-line reason (#1345)."""
    return stderr_reason(bytes(raw)) or ""


async def _read_stderr(process: asyncio.subprocess.Process, server: _Server) -> None:
    """Keep the child's last words for a failure reason; a session's log is not a payload."""
    assert process.stderr is not None
    while chunk := await process.stderr.read(4096):
        server.stderr.extend(chunk)
        if len(server.stderr) > 64 * 1024:
            del server.stderr[: len(server.stderr) - 64 * 1024]


async def _closed(process: asyncio.subprocess.Process) -> None:
    """Close the child's input now that its last turn is answered, and give it ``EXIT_GRACE``."""
    if process.stdin is not None:
        with contextlib.suppress(Exception):
            process.stdin.close()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), EXIT_GRACE)


async def _finish(process: asyncio.subprocess.Process) -> None:
    """End the child with everything it started, however the session ended."""
    if process.returncode is None:
        await stop_tree(process)
