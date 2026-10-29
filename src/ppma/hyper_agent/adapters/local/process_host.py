"""Launch a runtime on this machine in the one way that leaves an owner's own daemon alone.

Three decisions are worth stating, because each is a way a launcher can hurt somebody:

*No shell.* The command is an argv list handed to ``exec``, never a string handed to a shell, so a
model name or a path can never become a command (§8.4, D16).

*No guessing about identity.* A pid is reused by the operating system, so a remembered pid says
nothing on its own. :meth:`PosixProcessHost.running` reads the process's command line with ``ps``
and answers yes only when it still names the command PPMA launched. When ``ps`` cannot answer, the
answer is no — refusing to stop something is safe, stopping the owner's daemon is not (D11, D12).

*No force.* A stop sends ``SIGTERM`` and waits a bounded time for the process to leave. It never
escalates to ``SIGKILL``: a runtime that ignores a polite exit is reported as still running, which
is the truth, rather than killed on the owner's machine.

The launch itself is detached — its own session, no inherited descriptors, output appended to a log
beside the install records — so a runtime outlives the request that started it and does not hold
the GUI's terminal. The model store is the daemon's own default: this build reuses the models the
owner already downloaded rather than pulling a second copy into a PPMA-private directory, and it
deletes nothing, so a shared store stays shared (D12).

*The window is handed over, not assumed.* When the caller knows the context window this runtime
should serve, it is passed as an environment variable at launch rather than left to the daemon's
default. A default is smaller than what PPMA believes it may send, and the failure mode is the bad
one: a prompt that does not fit is cut by the runtime, silently, and the answer comes back looking
like any other (§20 R13). Nothing is set when the caller does not own the window.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from ppma.hyper_agent.ports.local_process import ProcessHandle

DEFAULT_PORT = 11434
"""Where a local runtime serves when an endpoint names no port: Ollama's own default."""

STOP_SECONDS = 5.0
"""How long a polite stop is given before the process is reported as still running."""

_POLL_SECONDS = 0.1

_LOOPBACK = frozenset({"127.0.0.1", "localhost"})
"""The hosts a managed runtime may serve. IPv6 loopback is left out: ``OLLAMA_HOST`` wants a
``host:port`` spelling this module would have to bracket, and a build that cannot verify a
spelling should not use it."""

_APP_PATHS = ("/Applications/Ollama.app/Contents/Resources/ollama",)
"""Where a runtime is installed without being on ``PATH``; macOS app installs land here."""

_COMMAND = "ollama"

_CONTEXT_ENV = "OLLAMA_CONTEXT_LENGTH"
"""The variable a runtime reads as its default window: PPMA sets it when it knows the window."""


class PosixProcessHost:
    """``LocalProcessHost`` over ``fork``/``exec``: the only place PPMA starts a runtime.

    Every operating-system call is injectable, so the rules above are tested without a daemon: the
    tests hand in a fake ``popen`` and a fake ``ps`` and assert what PPMA would have done.
    """

    def __init__(
        self,
        *,
        log_path: Path,
        command: str = _COMMAND,
        candidates: Sequence[str] = _APP_PATHS,
        which: Callable[[str], str | None] = shutil.which,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        env: Callable[[], dict[str, str]] = lambda: dict(os.environ),
        kill: Callable[[int, int], None] = os.kill,
        command_line: Callable[[int], str | None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._log_path = log_path
        self._command = command
        self._candidates = candidates
        self._which = which
        self._popen = popen
        self._env = env
        self._kill = kill
        self._command_line = command_line if command_line is not None else _ps_command_line
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep

    def available(self) -> str | None:
        """The runtime this machine already has, preferring what ``PATH`` resolves."""
        found = self._which(self._command)
        if found:
            return found
        for path in self._candidates:
            if Path(path).is_file() and os.access(path, os.X_OK):
                return path
        return None

    def start(self, endpoint: str, *, context_tokens: int | None = None) -> ProcessHandle:
        """Launch ``<runtime> serve`` for a loopback endpoint, detached, logging to ``log_path``.

        ``context_tokens`` pins the window this runtime loads a model with, so the window PPMA
        routes against is the window the engine actually has (§20 R13). A non-positive or absurd
        value is refused rather than handed on: an engine told "0" is not a smaller engine, it is
        an engine that misreads every prompt.
        """
        executable = self.available()
        if executable is None:
            raise OSError(f"no {self._command} executable on this machine")
        if context_tokens is not None and context_tokens <= 0:
            raise ValueError(f"a context window must be positive, not {context_tokens}")
        host, port = split_endpoint(endpoint)
        served = f"{host}:{port}"
        environment = dict(self._env())
        environment["OLLAMA_HOST"] = served
        environment.pop(_CONTEXT_ENV, None)
        if context_tokens is not None:
            environment[_CONTEXT_ENV] = str(context_tokens)
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("ab", buffering=0) as log:
            process = self._popen(
                [executable, "serve"],
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
                close_fds=True,
            )
        return ProcessHandle(
            pid=process.pid,
            endpoint=endpoint,
            command=Path(executable).name,
            started_at=self._clock(),
        )

    def running(self, handle: ProcessHandle) -> bool:
        """Whether that pid is alive and still runs the command PPMA launched there."""
        command = self._command_line(handle.pid)
        if command is None:
            # ``ps`` could not answer: an unknown process is not PPMA's to stop (D11).
            return False
        return Path(command.split(maxsplit=1)[0]).name == handle.command

    def stop(self, handle: ProcessHandle) -> bool:
        """Ask it to exit, and report whether it did; never escalate past ``SIGTERM``."""
        if not self.running(handle):
            return False
        try:
            self._kill(handle.pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        deadline = self._monotonic() + STOP_SECONDS
        while self._monotonic() < deadline:
            if not self.running(handle):
                return True
            self._sleep(_POLL_SECONDS)
        return not self.running(handle)


def split_endpoint(endpoint: str) -> tuple[str, int]:
    """The loopback host and port a managed runtime may serve, refusing anything else.

    A local engine is loopback by definition (§8.4): a non-``http`` scheme, a routable host or a
    missing port is a programming error at the wiring, not an owner's mistake to see in the GUI.
    """
    parsed = urlparse(endpoint)
    if parsed.scheme != "http":
        raise ValueError(f"a managed runtime serves http on loopback, not {parsed.scheme!r}")
    host = parsed.hostname or ""
    if host not in _LOOPBACK:
        raise ValueError(f"a managed runtime serves loopback, not {host!r}")
    port = parsed.port or DEFAULT_PORT
    return host, port


def _ps_command_line(pid: int) -> str | None:
    """The command line of ``pid`` as ``ps`` reports it, or ``None`` when it cannot be read."""
    try:
        # argv, no shell, and only used to read one process's own command line.
        result = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    text = result.stdout.decode(errors="replace").strip()
    return text or None
