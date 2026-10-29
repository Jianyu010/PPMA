"""#773 D1: starting a runtime PPMA owns, and proving a pid is still the one it started.

Every operating-system call is injected, so these assertions describe a launch and a stop rather
than whatever daemons happen to run on the machine. The identity rule is the one worth reading
twice: a remembered pid is not ownership, because the system reuses pids, so the host re-reads the
process's command line and refuses to stop anything it cannot recognise.
"""

from __future__ import annotations

import signal
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from ppma.hyper_agent.adapters.local import process_host
from ppma.hyper_agent.adapters.local.process_host import (
    DEFAULT_PORT,
    STOP_SECONDS,
    PosixProcessHost,
    split_endpoint,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle

PID = 4321


class _Popen:
    """A ``subprocess.Popen`` stand-in that records how it was called."""

    def __init__(self) -> None:
        self.pid = PID
        self.argv: list[str] = []
        self.options: dict[str, object] = {}

    def __call__(self, argv: list[str], **options: object) -> subprocess.Popen[bytes]:
        self.argv = argv
        self.options = options
        return cast("subprocess.Popen[bytes]", self)


def _host(
    tmp_path: Path,
    *,
    which: Callable[[str], str | None] = lambda name: "/opt/bin/ollama",
    candidates: Sequence[str] = (),
    env: Callable[[], dict[str, str]] = lambda: {"PATH": "/opt/bin", "HOME": "/home/owner"},
    kill: Callable[[int, int], None] = lambda pid, sig: None,
    command_line: Callable[[int], str | None] = lambda pid: "ollama serve",
    monotonic: Callable[[], float] = lambda: 0.0,
    sleep: Callable[[float], None] = lambda seconds: None,
) -> tuple[PosixProcessHost, _Popen]:
    popen = _Popen()
    host = PosixProcessHost(
        log_path=tmp_path / "logs" / "local-runtime.log",
        which=which,
        candidates=candidates,
        popen=popen,
        env=env,
        kill=kill,
        command_line=command_line,
        monotonic=monotonic,
        sleep=sleep,
    )
    return host, popen


def _handle(command: str = "ollama") -> ProcessHandle:
    return ProcessHandle(
        pid=PID,
        endpoint="http://127.0.0.1:11434",
        command=command,
        started_at=datetime(2026, 10, 24, tzinfo=UTC),
    )


def test_the_command_is_argv_never_a_shell(tmp_path: Path) -> None:
    """D16: the launch is an argv list, so a model name or path is never a shell word."""
    host, popen = _host(tmp_path)
    handle = host.start("http://127.0.0.1:11434")
    assert popen.argv == ["/opt/bin/ollama", "serve"]
    assert "shell" not in popen.options
    assert handle.pid == PID
    assert handle.command == "ollama"
    assert handle.endpoint == "http://127.0.0.1:11434"


def test_the_launch_is_detached_and_leaves_the_model_store_alone(tmp_path: Path) -> None:
    host, popen = _host(tmp_path)
    host.start("http://127.0.0.1:11434")
    options = popen.options
    assert options["start_new_session"] is True
    assert options["close_fds"] is True
    assert options["stdin"] is subprocess.DEVNULL
    environment = options["env"]
    assert isinstance(environment, dict)
    assert environment["OLLAMA_HOST"] == "127.0.0.1:11434"
    # The owner's downloaded models stay where the owner's runtime keeps them (D12).
    assert "OLLAMA_MODELS" not in environment
    assert (tmp_path / "logs" / "local-runtime.log").is_file()
    assert options["stderr"] is options["stdout"]


def test_a_named_port_reaches_the_runtime_as_an_environment_value(tmp_path: Path) -> None:
    host, popen = _host(tmp_path)
    host.start("http://127.0.0.1:11500")
    environment = popen.options["env"]
    assert isinstance(environment, dict)
    assert environment["OLLAMA_HOST"] == "127.0.0.1:11500"


def test_the_window_ppma_asks_for_is_the_window_the_runtime_loads(tmp_path: Path) -> None:
    """R13: the daemon is told the window, so it never runs one PPMA cannot see."""
    host, popen = _host(tmp_path)
    host.start("http://127.0.0.1:11434", context_tokens=8192)
    environment = popen.options["env"]
    assert isinstance(environment, dict)
    assert environment["OLLAMA_CONTEXT_LENGTH"] == "8192"


def test_an_inherited_window_is_cleared_when_ppma_starts_the_runtime_itself(
    tmp_path: Path,
) -> None:
    """A value the owner's shell exported must not decide what PPMA's own daemon reads.

    Otherwise the runtime would run a window chosen outside PPMA while PPMA routes against the one
    its catalog believes, which is exactly the silent mismatch this hand-over exists to prevent.
    """
    host, popen = _host(
        tmp_path,
        env=lambda: {"PATH": "/opt/bin", "OLLAMA_CONTEXT_LENGTH": "512"},
    )
    host.start("http://127.0.0.1:11434")
    environment = popen.options["env"]
    assert isinstance(environment, dict)
    assert "OLLAMA_CONTEXT_LENGTH" not in environment


def test_a_window_of_zero_is_refused_before_anything_is_launched(tmp_path: Path) -> None:
    host, popen = _host(tmp_path)
    with pytest.raises(ValueError, match="must be positive"):
        host.start("http://127.0.0.1:11434", context_tokens=0)
    assert popen.argv == []


def test_starting_without_a_runtime_on_the_machine_is_an_oserror(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, which=lambda name: None)
    with pytest.raises(OSError, match="no ollama executable"):
        host.start("http://127.0.0.1:11434")


def test_a_runtime_is_found_on_path_before_the_app_bundle(tmp_path: Path) -> None:
    host, _ = _host(tmp_path)
    assert host.available() == "/opt/bin/ollama"


def test_an_app_bundle_counts_when_path_does_not(tmp_path: Path) -> None:
    bundle = tmp_path / "Ollama.app" / "Contents" / "Resources" / "ollama"
    bundle.parent.mkdir(parents=True)
    bundle.write_text("#!/bin/sh\n", encoding="utf-8")
    bundle.chmod(0o755)
    host, _ = _host(tmp_path, which=lambda name: None, candidates=(str(bundle),))
    assert host.available() == str(bundle)


def test_nothing_available_answers_none(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, which=lambda name: None, candidates=("/nonexistent/ollama",))
    assert host.available() is None


def test_identity_is_the_command_not_the_pid(tmp_path: Path) -> None:
    host, _ = _host(tmp_path)
    assert host.running(_handle()) is True


def test_a_reused_pid_is_not_the_process_ppma_started(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, command_line=lambda pid: "python3 -m http.server")
    assert host.running(_handle()) is False


def test_an_unreadable_process_is_not_ppmas_to_stop(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, command_line=lambda pid: None)
    assert host.running(_handle()) is False


def test_an_unknown_process_is_never_signalled(tmp_path: Path) -> None:
    sent: list[tuple[int, int]] = []
    host, _ = _host(
        tmp_path,
        command_line=lambda pid: "/usr/bin/other-daemon",
        kill=lambda pid, sig: sent.append((pid, sig)),
    )
    assert host.stop(_handle()) is False
    assert sent == []


def test_stop_asks_politely_and_reports_that_it_left(tmp_path: Path) -> None:
    sent: list[tuple[int, int]] = []
    alive = [True]

    def command_line(pid: int) -> str | None:
        return "ollama serve" if alive[0] else None

    def kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        alive[0] = False

    host, _ = _host(tmp_path, command_line=command_line, kill=kill)
    assert host.stop(_handle()) is True
    assert sent == [(PID, signal.SIGTERM)]


def test_a_runtime_already_gone_is_a_polite_yes(tmp_path: Path) -> None:
    def vanish(pid: int, sig: int) -> None:
        raise ProcessLookupError

    host, _ = _host(tmp_path, kill=vanish)
    assert host.stop(_handle()) is True


def test_a_runtime_that_ignores_the_ask_is_reported_not_killed(tmp_path: Path) -> None:
    sent: list[tuple[int, int]] = []
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    host, _ = _host(
        tmp_path,
        kill=lambda pid, sig: sent.append((pid, sig)),
        monotonic=lambda: now[0],
        sleep=sleep,
    )
    assert host.stop(_handle()) is False
    # One polite signal, and never a forced one however long it takes to leave.
    assert sent == [(PID, signal.SIGTERM)]
    assert now[0] >= STOP_SECONDS


def test_a_loopback_endpoint_without_a_port_uses_the_runtime_default() -> None:
    assert split_endpoint("http://127.0.0.1") == ("127.0.0.1", DEFAULT_PORT)


def test_localhost_is_accepted_as_loopback() -> None:
    assert split_endpoint("http://localhost:11434") == ("localhost", 11434)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:11434",
        "http://10.0.0.5:11434",
        "http://ollama.internal:11434",
        "http://[::1]:11434",
        "127.0.0.1:11434",
    ],
)
def test_a_runtime_is_never_asked_to_bind_anything_but_loopback(endpoint: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        split_endpoint(endpoint)


def test_ps_is_asked_about_that_one_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"ollama serve\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert process_host._ps_command_line(PID) == "ollama serve"
    assert seen == [["ps", "-o", "command=", "-p", str(PID)]]


def test_ps_failure_reads_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, 1, stdout=b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert process_host._ps_command_line(PID) is None
