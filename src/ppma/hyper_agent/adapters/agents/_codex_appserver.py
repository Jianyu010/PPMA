"""Codex's app server over stdio: one turn that takes input while it runs (#279).

``codex exec`` takes one prompt and exits, so a mission on codex has no channel for input that
arrives while it runs: its dispatch declares nothing and the Core keeps the input for the
mission's next turn (ADR-0044 §6.2). Codex's app server exposes the running turn as an object
with an id, and ``turn/steer`` adds input to the turn that is still running, refusing when
``expectedTurnId`` is not the active turn. This module speaks that protocol over the child's
stdio: it opens a thread, asks for one turn, writes each input the mailbox hands over as a steer
on that turn, and ends the session on ``turn/completed`` — the last moment at which the session
could still have run the input it was given.

The shapes are Codex's own, from ``codex app-server generate-json-schema``: the fields sent and
read below are the ones that schema requires. A request the server sends that this client does
not implement — an approval prompt — is answered as an error, which the server reads as a
refusal: a mission approves nothing on its own (invariant 4).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class LiveTurn:
    """One app-server session asked for a mission, whose turn takes input while it runs.

    ``prompt`` is the ask's rendered body, sent as the first user input of the turn; ``inbox`` is
    the mailbox the session reads while it works, taken from ``AskRequest.live``. ``replay`` is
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
    """What one app-server turn answered, with the thread and turn it ran in."""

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


class _Server:
    """The child's JSON-RPC channel: numbered requests, notifications, and its stdout loop."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next = 0
        self._write = asyncio.Lock()
        self.stderr = bytearray()
        self.exited = asyncio.Event()
        self.completed = asyncio.Event()
        self.thread_id = ""
        self.turn_id = ""
        self.answer: str | None = None
        self.usage: Usage | None = None
        self.failure: str | None = None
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
            self.broken = "app-server message exceeds the stream limit"
        except PermanentInferenceError as exc:
            self.broken = str(exc)
        finally:
            self.exited.set()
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
                asyncio.get_running_loop().create_task(self._quiet_send(not_supported))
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

    def _notification(self, method: str, params: Any) -> None:
        params = params if isinstance(params, dict) else {}
        if method == "turn/started":
            self.turn_id = _ident(params.get("turn")) or self.turn_id
        elif method == "item/completed":
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") == ANSWER:
                text = item.get("text")
                if not isinstance(text, str):
                    raise PermanentInferenceError("codex: malformed agent answer event")
                # The newest answer is the turn's: a steer mid-turn lets the model say more. A
                # message the server marks as commentary is preamble it may still add to, so it
                # becomes the answer only when the turn says nothing else.
                if item.get("phase") != COMMENTARY or self.answer is None:
                    self.answer = text
        elif method == "thread/tokenUsage/updated":
            self.usage = _usage(params.get("tokenUsage")) or self.usage
        elif method == "error":
            # An error the server says it will retry is not the turn's failure; the turn that
            # ends still decides, through its own status.
            if not params.get("willRetry"):
                self.failure = _reason_of(params.get("error")) or self.failure
        elif method == "turn/completed":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            self.turn_id = _ident(turn) or self.turn_id
            if turn.get("status") == "failed":
                self.failure = _reason_of(turn.get("error")) or "the turn failed"
            self.completed.set()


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


async def run_live_turn(call: LiveTurn) -> LiveAnswer:
    """Run one codex turn over the app server, taking the mailbox's input while it runs.

    The first input opens the turn; each later one is a ``turn/steer`` on the same turn, so the
    model sees it before it answers. The mailbox is closed the moment ``turn/completed`` arrives,
    because nothing after it could run: a delivery refused then is one the Core keeps for the
    mission's next turn (ADR-0044 §6.2) rather than one accepted for a turn that never comes.
    """
    process = await spawn_cli(call.argv, call.env, call.cwd, limit=MAX_STDOUT_LINE)
    server = _Server(process)
    reading = asyncio.create_task(server.read(), name="codex-app-server")
    errors = asyncio.create_task(_read_stderr(process, server), name="codex-app-server-errors")
    try:
        async with asyncio.timeout(call.timeout):
            try:
                await _handshake(server)
                await _turn(server, call)
            except _Ended as exc:
                # The child stopped while a request was still waiting for its answer.
                raise _exited(server) from exc
            answer = _answer(server)
        await _closed(process)
        return answer
    except TimeoutError:
        raise
    finally:
        call.inbox.close()
        for task in (reading, errors):
            task.cancel()
        await asyncio.gather(reading, errors, return_exceptions=True)
        await _finish(process)


async def _handshake(server: _Server) -> None:
    """Introduce the client and open the thread this mission's turn runs in."""
    await server.request(
        "initialize", {"clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION}}
    )
    await server.send({"method": "initialized"})


async def _turn(server: _Server, call: LiveTurn) -> None:
    """Open the thread, start the turn with the prompt, and pump the mailbox into it."""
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
    started = await server.request(
        "turn/start",
        {
            "threadId": server.thread_id,
            "input": [{"type": "text", "text": call.prompt}],
            **({"effort": call.effort} if call.effort else {}),
        },
    )
    server.turn_id = _ident(started.get("turn")) or server.turn_id
    pump = asyncio.create_task(_pump(server, call), name="codex-app-server-input")
    try:
        await _ended(server)
    finally:
        call.inbox.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


async def _pump(server: _Server, call: LiveTurn) -> None:
    """Write every input the mailbox hands over as a steer on the turn that is running."""
    try:
        for message in call.replay:
            if not await _steer(server, message):
                return
        while True:
            text = await call.inbox.take()
            if text is None or not await _steer(server, text):
                return
    except (BrokenPipeError, ConnectionResetError, ValueError, _Ended):
        return  # the session ended first; whatever it answered is what the turn has


async def _steer(server: _Server, text: str) -> bool:
    """Add ``text`` to the running turn; ``False`` once the server refuses (the turn is over)."""
    try:
        await server.request(
            "turn/steer",
            {
                "threadId": server.thread_id,
                "expectedTurnId": server.turn_id,
                "input": [{"type": "text", "text": text}],
            },
        )
    except _Refused:
        return False
    return True


async def _ended(server: _Server) -> None:
    """Wait until the turn completes or the child stops; whichever comes first decides."""
    completed = asyncio.create_task(server.completed.wait(), name="codex-turn-completed")
    exited = asyncio.create_task(server.exited.wait(), name="codex-app-server-exit")
    try:
        await asyncio.wait({completed, exited}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        completed.cancel()
        exited.cancel()


def _answer(server: _Server) -> LiveAnswer:
    """The turn's answer, or the failure that stands in for it."""
    if server.broken is not None:
        raise PermanentInferenceError(f"codex: {server.broken}")
    if server.failure is not None:
        error = ProviderUnavailableError(f"codex: provider reported failure: {server.failure}")
        error.reason = server.failure
        raise error
    if not server.completed.is_set():
        raise _exited(server)
    if server.answer is None:
        raise PermanentInferenceError("codex: no completed model answer")
    return LiveAnswer(
        text=server.answer,
        usage=server.usage or Usage(),
        thread_id=server.thread_id,
        turn_id=server.turn_id,
    )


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
    """Close the child's input now that its turn is answered, and give it ``EXIT_GRACE``."""
    if process.stdin is not None:
        with contextlib.suppress(Exception):
            process.stdin.close()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), EXIT_GRACE)


async def _finish(process: asyncio.subprocess.Process) -> None:
    """End the child with everything it started, however the session ended."""
    if process.returncode is None:
        await stop_tree(process)
