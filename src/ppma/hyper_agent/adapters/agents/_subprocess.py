"""Running the Claude Code CLI as a child process: the invocation, the runner, the env scrub.

Kept apart from ``claude_code`` so the agent is about prompts and results and this module about
processes. ``run_subprocess`` is the default ``Runner``; tests inject a stub. A timeout kills the
child and re-raises ``TimeoutError`` for the agent to classify as transient.

The child leads its own session and process group, so a kill reaches everything it started (a
tool-using agent's grandchildren, the sandbox wrapper's child), not only the direct child (#164).

A streamed event longer than ``MAX_STDOUT_LINE`` is dropped, not fatal: the stream is bounded, and
the ask keeps its answer (see the constant).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ppma.hyper_agent.adapters.agents._sandbox import ENV_SECRETS
from ppma.hyper_agent.ports.ask import LiveInputSource

SCRUBBED_ENV = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "AI_AGENT",
    "MCP_CONNECTION_NONBLOCKING",
    "MCP_SERVER_CONNECTION_BATCH_SIZE",
    *ENV_SECRETS,
)
"""Environment variables removed from the child: the markers of a running Claude Code session
(so it runs from inside one), the MCP knobs such a session sets, and PPMA's owner token
(ADR-0030; no agent may hold it)."""

SCRUBBED_PREFIX = "CLAUDE"
"""Every ``CLAUDE*`` variable is a host session's unless ``KEPT_CLAUDE_ENV`` names it (#586).

A sidecar started from a Claude Code session inherits its variables, a messaging socket and
token for the host and a flag saying a host refreshes auth among them; the desktop app adds more
with each release, so a prefix rule rather than a list."""

KEPT_CLAUDE_ENV = (
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH",
    "CLAUDE_CODE_SKIP_VERTEX_AUTH",
    "CLAUDE_CODE_SKIP_FOUNDRY_AUTH",
    "CLAUDE_CODE_CLIENT_CERT",
    "CLAUDE_CODE_CLIENT_KEY",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "CLAUDE_CODE_GIT_BASH_PATH",
)
"""The user's own configuration of the CLI (login, provider, certificates, Windows shell).

``CLAUDE_CODE_OAUTH_TOKEN`` is the CLI's headless login (``claude setup-token``): without it a
child on such an install cannot authenticate. A desktop Code host does not export it (it
refreshes auth over its messaging socket, which is dropped)."""


@dataclass(frozen=True, slots=True)
class Invocation:
    """One CLI run; optional stdout callback consumes each line without its newline."""

    argv: tuple[str, ...]
    stdin: bytes
    timeout: float
    env: Mapping[str, str]
    cwd: Path
    stdout_line: Callable[[bytes], None] | None = None


@dataclass(frozen=True, slots=True)
class LiveInvocation:
    """A CLI run whose input stays open: more user messages join it while it works (#279).

    ``message`` is the first user message, already encoded in the engine's streaming form as one
    line, its newline included; ``encode`` encodes each later one the same way, so the encoding
    stays the adapter's business while the pipe stays this module's. ``on_line`` sees every
    stdout line and returns whether the session should keep its input open: ``False`` on the
    answer to the newest message written, which closes the input and lets the CLI exit. ``replay``
    is input a previous session of the same ask already took from ``inbox``: it was consumed
    rather than left queued, so this session has to run it too.
    """

    argv: tuple[str, ...]
    message: bytes
    timeout: float
    env: Mapping[str, str]
    cwd: Path
    inbox: LiveInputSource
    encode: Callable[[str], bytes]
    on_line: Callable[[bytes], bool]
    replay: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CompletedRun:
    """Exit code and output bytes (bounded diagnostic tails when streaming).

    ``dropped_events`` counts the events past ``MAX_STDOUT_LINE`` the stream skipped. No answer
    is built from their payloads, but a drop is worth saying out loud, so the agent logs it.
    """

    returncode: int
    stdout: bytes
    stderr: bytes
    dropped_events: int = 0


Runner = Callable[[Invocation], Awaitable[CompletedRun]]
LiveRunner = Callable[[LiveInvocation], Awaitable[CompletedRun]]

OUTPUT_TAIL = 64 * 1024
MAX_STDOUT_LINE = 32 * 1024 * 1024
"""The longest event the stream buffers before it gives up on that event; past it the event is
dropped and the stream carries on. Nothing in an answer is built from an event's payload: the
result and the Read metadata are small, so an event this long is a tool result echoing a file,
and failing the ask over one of those would throw the whole answer away — the #372 rule the
other adapters keep (an oversized body never fails the ask).
"""


async def _stream_output(
    process: asyncio.subprocess.Process, call: Invocation
) -> tuple[bytes, bytes, int]:
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    assert call.stdout_line is not None

    async def write() -> None:
        assert process.stdin is not None
        try:
            process.stdin.write(call.stdin)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    dropped = [0]
    writer = asyncio.create_task(write())
    stdout = asyncio.create_task(
        _read_stream(process.stdout, lines=True, on_line=call.stdout_line, dropped=dropped)
    )
    stderr = asyncio.create_task(
        _read_stream(process.stderr, lines=False, on_line=None, dropped=dropped)
    )
    waiter = asyncio.create_task(process.wait())
    tasks = (writer, stdout, stderr, waiter)
    try:
        await asyncio.gather(*tasks)
        return stdout.result(), stderr.result(), dropped[0]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _read_stream(
    reader: asyncio.StreamReader,
    *,
    lines: bool,
    on_line: Callable[[bytes], None] | None,
    dropped: list[int],
) -> bytes:
    """Read a child's output, returning its bounded tail; ``[0]`` counts the events dropped.

    With ``lines`` each complete line goes to ``on_line`` as soon as it arrives, so an event
    past ``MAX_STDOUT_LINE`` costs only its own payload: the stream carries on (the #372 rule).
    """
    tail = bytearray()
    pending = bytearray()
    over = False  # this event is past the cap: its payload stays out of memory
    while chunk := await reader.read(64 * 1024):
        tail.extend(chunk)
        del tail[:-OUTPUT_TAIL]
        if not lines:
            continue
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            # Bound the line before copying it; readline's default 64 KiB limit is too small.
            if over or len(pending) + len(part) > MAX_STDOUT_LINE:
                if not over:
                    dropped[0] += 1
                over = True
            else:
                pending.extend(part)
            if index < len(parts) - 1:  # the event ended
                if not over and on_line is not None:
                    on_line(bytes(pending))
                pending.clear()
                over = False
    if lines and pending and not over and on_line is not None:
        on_line(bytes(pending))
    return bytes(tail)


def _windows() -> bool:
    """The branch is injectable in offline tests on non-Windows hosts."""
    return sys.platform == "win32"


_WINDOWS_NODE_ENTRYPOINTS = {
    "claude": ("@anthropic-ai", "claude-code", "cli.js"),
    "codex": ("@openai", "codex", "bin", "codex.js"),
}


def windows_cli_argv(argv: tuple[str, ...]) -> tuple[str, ...]:
    """Avoid executing npm .cmd/.bat shims through cmd.exe on native Windows.

    Windows may dispatch even shell=False batch wrappers through cmd.exe without
    escaping individual arguments (JSON schema/model strings can include shell
    metacharacters). Resolve the Claude Code bundled native executable or known legacy
    Node entrypoints directly. Native .exe installs are unchanged. Unknown
    batch wrappers fail closed rather than interpreting model arguments as shell code.
    """
    if not _windows() or not argv:
        return argv
    resolved = shutil.which(argv[0])
    if resolved is None:
        return argv  # the subprocess reports a missing CLI normally
    if Path(resolved).suffix.lower() not in {".bat", ".cmd"}:
        return (resolved, *argv[1:])
    name = Path(resolved).stem.lower()
    # Recent Claude Code npm installs wrap a native executable, not cli.js.
    # Call it directly: the cmd.exe shim would parse prompt/JSON arguments.
    if name == "claude":
        native = Path(resolved).parent.joinpath(
            "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe"
        )
        if native.is_file():
            return (str(native), *argv[1:])
    entry = _WINDOWS_NODE_ENTRYPOINTS.get(name)
    if entry is not None:
        script = Path(resolved).parent.joinpath("node_modules", *entry)
        node = shutil.which("node")
        if script.is_file() and node is not None:
            return (node, str(script), *argv[1:])
    raise OSError(
        "Windows CLI batch launcher cannot be invoked safely: "
        "install the official npm CLI with its Node entrypoint or a native executable"
    )


async def _stop_tree(process: asyncio.subprocess.Process) -> None:
    """Best-effort child-tree termination on Windows; process group on POSIX.

    Windows does not have os.killpg. taskkill /T traverses descendants, including the
    cmd.exe wrapper created by npm-installed .cmd launchers. Never use shell=True.
    A bounded fallback still kills/reaps the immediate child if taskkill is absent.
    """
    if _windows():
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(killer.wait(), timeout=3)
            except TimeoutError:
                killer.kill()
                await killer.wait()
        except OSError:
            pass
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        process.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(process.wait(), timeout=3)


EXIT_GRACE = 10.0
"""Seconds a finished streaming session may take to exit after its input is closed (#279).

The turn is answered by then, so a CLI that lingers past it is killed with what it started: the
answer is in hand and the group must not outlive the attempt."""


STREAM_LIMIT = 64 * 1024
"""The ``StreamReader`` line limit asyncio starts with; a reader that takes whole messages
(the app server's JSON-RPC lines) may need more, because one answer is one line."""


async def stop_tree(process: asyncio.subprocess.Process) -> None:
    """End ``process`` and everything it started (the public name of ``_stop_tree``)."""
    await _stop_tree(process)


async def spawn_cli(
    argv: tuple[str, ...], env: Mapping[str, str], cwd: Path, *, limit: int = STREAM_LIMIT
) -> asyncio.subprocess.Process:
    """Start a CLI with piped stdio in its own session/process group (#164).

    ``limit`` bounds one stdout line for a reader that takes whole messages; its default is the
    limit asyncio would have used, so passing none of this changes nothing.
    """
    return await _spawn(argv, env, cwd, limit=limit)


async def _spawn(
    argv: tuple[str, ...], env: Mapping[str, str], cwd: Path, *, limit: int = STREAM_LIMIT
) -> asyncio.subprocess.Process:
    """Start a CLI with piped stdio in its own session/process group (#164)."""
    creation = (
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)}
        if _windows()
        else {"start_new_session": True}
    )
    return await asyncio.create_subprocess_exec(
        *windows_cli_argv(argv),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env),
        cwd=str(cwd),
        limit=limit,
        **creation,
    )


async def run_subprocess(call: Invocation) -> CompletedRun:
    """Run a headless CLI with stdin, not a shell, and reap children on exit.

    POSIX children get their own session/process group. Windows children get their
    own process group and on timeout/cancellation taskkill terminates descendants.
    """
    process = await _spawn(call.argv, call.env, call.cwd)
    try:
        if call.stdout_line is None:
            stdout, stderr = await asyncio.wait_for(process.communicate(call.stdin), call.timeout)
            dropped = 0
        else:
            stdout, stderr, dropped = await asyncio.wait_for(
                _stream_output(process, call), call.timeout
            )
    except BaseException:
        await _stop_tree(process)
        raise
    return CompletedRun(process.returncode or 0, stdout, stderr, dropped)


async def run_live_subprocess(call: LiveInvocation) -> CompletedRun:
    """Run a CLI whose input stays open for messages that arrive while it works (#279).

    The first message is written at once and the input stays open. Each message the mailbox hands
    over is written as the next user message of the same session. ``on_line`` ends the session on
    the answer to the newest message written: the mailbox is closed and the input shut, and the
    CLI exits by itself or is killed with what it started after ``EXIT_GRACE``. The bound covers
    the answer, not the exit: a turn answered inside it is returned even when the child lingers.
    """
    process = await _spawn(call.argv, call.env, call.cwd)
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    finished = asyncio.Event()
    dropped = [0]
    killed = False

    async def pump() -> None:
        assert process.stdin is not None
        try:
            process.stdin.write(call.message)
            await process.stdin.drain()
            for replay in call.replay:
                process.stdin.write(call.encode(replay))
                await process.stdin.drain()
            while True:
                text = await call.inbox.take()
                if text is None:
                    return
                process.stdin.write(call.encode(text))
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, ValueError):
            pass  # the session ended first; its answer is what the transcript has

    def on_line(line: bytes) -> None:
        if call.on_line(line):
            return
        finished.set()
        # The answer decides the session, and the pump is still waiting inside ``take`` for a
        # message the engine would never run: close the mailbox here rather than when the child
        # is reaped, so delivery says no to the caller that would otherwise lose the input.
        call.inbox.close()

    async def supervise() -> None:
        nonlocal killed
        assert process.stdin is not None
        answered = asyncio.create_task(finished.wait(), name="mission-live-answer")
        try:
            await asyncio.wait({answered, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            answered.cancel()  # a timed-out or cancelled session must not leave it pending
        with contextlib.suppress(Exception):
            process.stdin.close()
        writer.cancel()
        # The pump is the only reader and it is being cancelled, so from here on no message the
        # mailbox accepts would run: it ends here whatever ended the session, not only on an
        # answer (#1910).
        call.inbox.close()
        if waiter.done():
            return  # the CLI exited before the turn was answered (an error, or a shorter run)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), EXIT_GRACE)
        except TimeoutError:
            killed = True
            await _stop_tree(process)

    stdout = asyncio.create_task(
        _read_stream(process.stdout, lines=True, on_line=on_line, dropped=dropped)
    )
    stderr = asyncio.create_task(
        _read_stream(process.stderr, lines=False, on_line=None, dropped=dropped)
    )
    writer = asyncio.create_task(pump())
    waiter = asyncio.create_task(process.wait())
    tasks = (writer, stdout, stderr, waiter)
    try:
        try:
            await asyncio.wait_for(supervise(), call.timeout)
        except TimeoutError:
            if not finished.is_set():
                raise
            # The turn was answered within the bound and only the exit ran past it. Discarding an
            # answer in hand would buy a retry of a question the engine already answered.
            killed = True
            await _stop_tree(process)
        await asyncio.gather(stdout, stderr)
        code = 0 if killed else (process.returncode or 0)
        return CompletedRun(code, stdout.result(), stderr.result(), dropped[0])
    except BaseException:
        await _stop_tree(process)
        raise
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def scrub_env(environ: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``environ`` without a host session's variables and PPMA's secrets.

    Drops ``SCRUBBED_ENV`` and every ``CLAUDE*`` variable that ``KEPT_CLAUDE_ENV`` does not name.
    """
    blocked = {key.casefold() for key in SCRUBBED_ENV}
    kept = {key.casefold() for key in KEPT_CLAUDE_ENV}
    prefix = SCRUBBED_PREFIX.casefold()

    def allowed(key: str) -> bool:
        folded = key.casefold()
        if folded in blocked:
            return False
        return not folded.startswith(prefix) or folded in kept

    return {key: value for key, value in environ.items() if allowed(key)}


PROXY_ENV = ("http_proxy", "https_proxy", "all_proxy")
"""Variables that name a proxy (any case); one present means the environment chose already."""

LOOPBACK = ("localhost", "127.0.0.1", "::1")
"""Always in a filled ``NO_PROXY``: PPMA's own API on loopback never goes through the proxy."""


@dataclass(frozen=True, slots=True)
class SystemProxies:
    """The OS proxy settings: a proxy URL per scheme and the hosts that bypass it."""

    http: str | None = None
    https: str | None = None
    exceptions: tuple[str, ...] = ()


def system_proxies() -> SystemProxies:
    """The macOS system proxy (System Settings → Network → Proxies), read as ``urllib`` reads it.

    Elsewhere a proxy lives only in the environment, so there is nothing to add.
    """
    if sys.platform != "darwin":
        return SystemProxies()
    import urllib.request

    # Defined only on macOS, so typeshed leaves it out.
    found: dict[str, str] = getattr(urllib.request, "getproxies_macosx_sysconf")()  # noqa: B009
    exceptions: tuple[str, ...] = ()
    try:
        import _scproxy  # type: ignore[import-not-found]  # CPython's macOS-only helper

        exceptions = tuple(str(host) for host in _scproxy._get_proxy_settings()["exceptions"])
    except (ImportError, KeyError, TypeError, OSError):
        pass
    return SystemProxies(http=found.get("http"), https=found.get("https"), exceptions=exceptions)


def child_env(
    environ: Mapping[str, str],
    *,
    system_proxies: Callable[[], SystemProxies] = system_proxies,
) -> dict[str, str]:
    """A CLI agent's environment: ``scrub_env``, plus the system proxy when none is named.

    The CLIs use only a proxy their environment names. An app started from the Dock gets
    launchd's environment, which names none, so on a network that needs the system proxy every
    ask failed (``403 Request not allowed``, #581). A proxy the environment names is kept.
    """
    env = scrub_env(environ)
    if any(key.casefold() in PROXY_ENV for key in env):
        return env
    found = system_proxies()
    https = found.https or found.http
    http = found.http or found.https
    if https is None or http is None:
        return env
    env["HTTPS_PROXY"] = https
    env["HTTP_PROXY"] = http
    if not any(key.casefold() == "no_proxy" for key in env):
        hosts = [*LOOPBACK, *(host for host in found.exceptions if host != "<local>")]
        env["NO_PROXY"] = ",".join(dict.fromkeys(hosts))
    return env
