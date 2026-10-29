"""Launch a runtime on this machine in the one way that leaves an owner's own daemon alone.

Three decisions are worth stating, because each is a way a launcher can hurt somebody:

*No shell.* The command is an argv list handed to ``exec``, never a string handed to a shell, so a
model name or a path can never become a command (§8.4, D16).

*No guessing about identity.* A pid is reused by the operating system, so a remembered pid says
nothing on its own, and neither does its command name: an owner who runs ``ollama serve`` from the
same path has a process no name can tell from PPMA's. :meth:`PosixProcessHost.running` therefore
re-reads what the process says about itself — the whole command line, and the wall-clock moment it
started — and answers yes only when both still name the launch PPMA recorded. When ``ps`` cannot
answer, or a handle never wrote its launch down, the answer is no: refusing to stop something is
safe, stopping the owner's daemon is not (D11, D12).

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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from ppma.hyper_agent.ports.local_process import ProcessHandle

DEFAULT_PORT = 11434
"""Where a local runtime serves when an endpoint names no port: Ollama's own default."""

STOP_SECONDS = 5.0
"""How long a polite stop is given before the process is reported as still running."""

_POLL_SECONDS = 0.1

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
"""The hosts a managed runtime may serve, both loopbacks included. ``::1`` is spelled bracketed in
``OLLAMA_HOST`` (``[::1]:11434``), the form the runtime parses, so a host that serves the daemon on
IPv6 only is manageable rather than reported as not loopback (#2024)."""

_APP_PATHS = ("/Applications/Ollama.app/Contents/Resources/ollama",)
"""Where a runtime is installed without being on ``PATH``; macOS app installs land here."""

_COMMAND = "ollama"

_CONTEXT_ENV = "OLLAMA_CONTEXT_LENGTH"
"""The variable a runtime reads as its default window: PPMA sets it when it knows the window."""

START_SECONDS = 2.0
"""How far a process's reported start may sit from the moment PPMA recorded, and still be the same
launch. ``ps`` prints whole seconds and the record is taken just after the process exists, so the
two differ by up to a second; anything further apart is a different process that took the pid."""

_DAYS = frozenset({"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"})
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
"""``ps``'s stamp is read against English names: ``LC_ALL=C`` is handed to ``ps`` so a machine whose
terminal speaks another language still answers in one spelling this module can read."""


@dataclass(frozen=True)
class ProcessFacts:
    """What a live pid says about itself: the command line it runs, and when it started."""

    command_line: str
    started_at: datetime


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
        facts: Callable[[int], ProcessFacts | None] | None = None,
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
        self._facts = facts if facts is not None else read_process_facts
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
        served = _host_and_port(host, port)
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
            argv=(executable, "serve"),
            started_at=self._clock(),
        )

    def running(self, handle: ProcessHandle) -> bool:
        """Whether that pid is alive and still *this* launch, not one that merely looks like it."""
        facts = self._facts(handle.pid)
        if facts is None:
            # ``ps`` could not answer: an unknown process is not PPMA's to stop (D11).
            return False
        printed = facts.command_line.split()
        if not handle.argv or len(printed) != len(handle.argv):
            # A handle that never wrote its launch down cannot prove it owns this pid, and a line
            # ``ps`` cut short — or one whose argument held spaces, which ``ps`` joins with the
            # next — is not the launch either. PPMA launches only ``<runtime> serve``, so nothing
            # it started is ever refused for that.
            return False
        program, *tail = printed
        if Path(program).name.lower() != Path(handle.argv[0]).name.lower():
            # Not the path: ``ps`` prints the program the kernel started, which is the resolved one
            # (a Homebrew symlink reads as its cellar path) and, for a launcher that re-execs, not
            # even the same file. The name still says which program it is.
            return False
        if tuple(tail) != handle.argv[1:]:
            # The owner runs ``ollama serve`` from the same path, which reads exactly like PPMA's;
            # a different argument list settles it as not PPMA's at all.
            return False
        recorded = handle.started_at
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=UTC)
        # What separates PPMA's runtime from the owner's is *when* it started: a reused pid belongs
        # to a process that began later, so a stamp after the record is never the launch PPMA made.
        return 0.0 <= (recorded - facts.started_at).total_seconds() <= START_SECONDS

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


def _host_and_port(host: str, port: int) -> str:
    """``host:port`` as the runtime reads it: an IPv6 literal needs brackets, a name does not."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def read_process_facts(pid: int) -> ProcessFacts | None:
    """What ``pid`` says about itself as ``ps`` reports it, or ``None`` when it cannot be read.

    The two fields are read one call at a time on purpose: ``ps`` shares one line's width between
    the columns asked for, so ``command`` beside ``lstart`` is silently cut to a few characters and
    would never equal the argv PPMA launched. Read alone, each column is complete.
    """
    command = _ps_field("command=", pid)
    stamp = _ps_field("lstart=", pid)
    if command is None or stamp is None:
        return None
    return parse_process_facts(f"{command} {stamp}")


def _ps_field(field: str, pid: int) -> str | None:
    """One ``ps`` column for one pid, or ``None`` when ``ps`` cannot answer for it."""
    try:
        # argv, no shell, and only used to read one process's own facts.
        result = subprocess.run(
            ["ps", "-o", field, "-ww", "-p", str(pid)],
            capture_output=True,
            check=False,
            timeout=10,
            # The stamp is parsed against English names, so the terminal's language cannot decide
            # whether PPMA recognises its own runtime.
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode(errors="replace").strip() or None


def parse_process_facts(printed: str) -> ProcessFacts | None:
    """One ``ps`` line — ``<command line> <Day> <Mon> <d> <HH:MM:SS> <YYYY>`` — or ``None``.

    The command line is read from the right, because it is the field that may itself contain
    spaces; a line that does not end in a stamp this module can read says nothing it may act on.
    """
    parts = printed.strip().rsplit(maxsplit=5)
    if len(parts) != 6:
        return None
    command, weekday, month, day, clock, year = parts
    if not command or weekday not in _DAYS or month not in _MONTHS:
        return None
    try:
        hour, minute, second = (int(field) for field in clock.split(":"))
        printed_at = datetime(int(year), _MONTHS.index(month) + 1, int(day), hour, minute, second)
    except ValueError:
        return None
    # ``ps`` prints local wall-clock time with no zone, so the stamp is only an instant once it is
    # read back in the zone it was printed in.
    return ProcessFacts(command_line=command, started_at=printed_at.astimezone())
