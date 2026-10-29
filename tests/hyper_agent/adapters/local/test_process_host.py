"""#773 D1: starting a runtime PPMA owns, and proving a pid is still the one it started.

Every operating-system call is injected, so these assertions describe a launch and a stop rather
than whatever daemons happen to run on the machine. The identity rule is the one worth reading
twice: a remembered pid is not ownership, because the system reuses pids, so the host re-reads
what the process says about itself — the whole command line, and when it started — and refuses to
stop anything it cannot recognise. The case that makes both halves necessary is the owner's own
``ollama serve``: its command line is *identical* to the one PPMA launched, so only the start time
tells the two apart (F25).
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
    ProcessFacts,
    split_endpoint,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle

PID = 4321

STARTED = datetime(2026, 10, 24, tzinfo=UTC)
"""When the handle says its launch happened: what ``ps`` is expected to agree with."""

LAUNCH = "/opt/bin/ollama serve"
"""What ``ps`` prints for that launch, argv included."""

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
"""``ps`` prints its stamp in English whatever the terminal's locale, so the tests write it too."""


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
    facts: Callable[[int], ProcessFacts | None] = lambda pid: ProcessFacts(
        command_line=LAUNCH, started_at=STARTED
    ),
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
        facts=facts,
        monotonic=monotonic,
        sleep=sleep,
    )
    return host, popen


def _handle(
    *,
    command: str = "ollama",
    argv: tuple[str, ...] = ("/opt/bin/ollama", "serve"),
    started_at: datetime = STARTED,
) -> ProcessHandle:
    return ProcessHandle(
        pid=PID,
        endpoint="http://127.0.0.1:11434",
        command=command,
        argv=argv,
        started_at=started_at,
    )


def test_the_command_is_argv_never_a_shell(tmp_path: Path) -> None:
    """D16: the launch is an argv list, so a model name or path is never a shell word."""
    host, popen = _host(tmp_path)
    handle = host.start("http://127.0.0.1:11434")
    assert popen.argv == ["/opt/bin/ollama", "serve"]
    assert "shell" not in popen.options
    assert handle.pid == PID
    assert handle.command == "ollama"
    assert handle.argv == ("/opt/bin/ollama", "serve")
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
    host, _ = _host(tmp_path, facts=lambda pid: ProcessFacts("python3 -m http.server", STARTED))
    assert host.running(_handle()) is False


def test_the_owners_own_daemon_at_a_reused_pid_is_not_ppmas(tmp_path: Path) -> None:
    """F25: the same command line started at another time is somebody else's process.

    An owner who runs ``ollama serve`` from the same path has a process ``ps`` cannot tell from
    PPMA's by its command line at all, so the start time is the only thing that may be believed.
    Stopping that one would end a daemon PPMA never launched (D11, D12).
    """
    sent: list[tuple[int, int]] = []
    host, _ = _host(
        tmp_path,
        facts=lambda pid: ProcessFacts(LAUNCH, datetime(2026, 10, 23, 9, 0, tzinfo=UTC)),
        kill=lambda pid, sig: sent.append((pid, sig)),
    )
    assert host.running(_handle()) is False
    assert host.stop(_handle()) is False
    assert sent == []


def test_a_process_started_moments_before_the_handle_is_still_that_launch(tmp_path: Path) -> None:
    """``ps`` prints whole seconds, so a launch recorded just after the second still matches."""
    host, _ = _host(tmp_path, facts=lambda pid: ProcessFacts(LAUNCH, STARTED))
    just_after = datetime(2026, 10, 24, 0, 0, 0, 900_000, tzinfo=UTC)
    assert host.running(_handle(started_at=just_after)) is True


def test_a_launch_recorded_long_after_the_process_started_is_not_it(tmp_path: Path) -> None:
    host, _ = _host(
        tmp_path,
        facts=lambda pid: ProcessFacts(LAUNCH, datetime(2026, 10, 23, 20, 0, tzinfo=UTC)),
    )
    assert host.running(_handle()) is False


def test_an_extra_argument_is_not_the_process_ppma_started(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, facts=lambda pid: ProcessFacts(f"{LAUNCH} --verbose", STARTED))
    assert host.running(_handle()) is False


def test_a_handle_that_did_not_record_its_argv_is_not_ppmas_to_stop(tmp_path: Path) -> None:
    """A record that never wrote down the launch proves nothing, so it stops nothing."""
    host, _ = _host(tmp_path)
    assert host.running(_handle(argv=())) is False


def test_a_symlinked_runtime_reads_as_its_real_path_and_is_still_ppmas(tmp_path: Path) -> None:
    """``ps`` prints the program the kernel started: Homebrew's symlink reads as its cellar path."""
    real = tmp_path / "Cellar" / "ollama" / "bin" / "ollama"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    link = tmp_path / "bin" / "ollama"
    link.parent.mkdir()
    link.symlink_to(real)
    host, _ = _host(tmp_path, facts=lambda pid: ProcessFacts(f"{real} serve", STARTED))
    assert host.running(_handle(argv=(str(link), "serve"))) is True


def test_a_launcher_that_reexecs_itself_is_still_ppmas(tmp_path: Path) -> None:
    """A framework launcher is printed as a different file of the same name, and that is PPMA's."""
    host, _ = _host(
        tmp_path,
        facts=lambda pid: ProcessFacts(
            "/opt/Frameworks/Python.app/Contents/MacOS/Python serve", STARTED
        ),
    )
    assert host.running(_handle(argv=("/opt/bin/python", "serve"))) is True


def test_another_program_with_the_same_arguments_is_not_ppmas(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, facts=lambda pid: ProcessFacts("/usr/sbin/nginx serve", STARTED))
    assert host.running(_handle()) is False


def test_an_argument_holding_a_space_cannot_be_matched_and_is_refused(tmp_path: Path) -> None:
    """``ps`` joins argv with spaces, so a spaced argument is indistinguishable from several.

    PPMA only ever launches ``<runtime> serve``, so the refusal costs nothing, and guessing would
    be exactly the kind of "close enough" that ends the wrong process.
    """
    host, _ = _host(
        tmp_path, facts=lambda pid: ProcessFacts("/opt/bin/ollama serve --model llama 3", STARTED)
    )
    assert host.running(_handle(argv=("/opt/bin/ollama", "serve", "--model llama 3"))) is False


def test_an_unreadable_process_is_not_ppmas_to_stop(tmp_path: Path) -> None:
    host, _ = _host(tmp_path, facts=lambda pid: None)
    assert host.running(_handle()) is False


def test_an_unknown_process_is_never_signalled(tmp_path: Path) -> None:
    sent: list[tuple[int, int]] = []
    host, _ = _host(
        tmp_path,
        facts=lambda pid: ProcessFacts("/usr/bin/other-daemon", STARTED),
        kill=lambda pid, sig: sent.append((pid, sig)),
    )
    assert host.stop(_handle()) is False
    assert sent == []


def test_stop_asks_politely_and_reports_that_it_left(tmp_path: Path) -> None:
    sent: list[tuple[int, int]] = []
    alive = [True]

    def facts(pid: int) -> ProcessFacts | None:
        return ProcessFacts(LAUNCH, STARTED) if alive[0] else None

    def kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        alive[0] = False

    host, _ = _host(tmp_path, facts=facts, kill=kill)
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


def test_ipv6_loopback_is_accepted_as_loopback() -> None:
    """#2024: ``::1`` is the IPv6 loopback, so the endpoint accepts it like ``127.0.0.1``."""
    assert split_endpoint("http://[::1]:11434") == ("::1", 11434)


def test_an_ipv6_endpoint_reaches_the_runtime_bracketed(tmp_path: Path) -> None:
    """The runtime parses ``[::1]:11434``; an unbracketed ``::1:11434`` names no address at all."""
    host, popen = _host(tmp_path)
    host.start("http://[::1]:11434")
    environment = popen.options["env"]
    assert isinstance(environment, dict)
    assert environment["OLLAMA_HOST"] == "[::1]:11434"


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:11434",
        "http://10.0.0.5:11434",
        "http://ollama.internal:11434",
        "127.0.0.1:11434",
    ],
)
def test_a_runtime_is_never_asked_to_bind_anything_but_loopback(endpoint: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        split_endpoint(endpoint)


def test_ps_is_asked_about_that_one_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each column is read alone: ``ps`` cuts ``command`` to a few characters beside a stamp."""
    seen: list[list[str]] = []
    environments: list[dict[str, str]] = []

    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append(argv)
        environment = options.get("env")
        assert isinstance(environment, dict)
        environments.append(environment)
        printed = (
            b"/opt/bin/ollama serve\n" if "command=" in argv else b"Sat Oct 24 08:00:00 2026\n"
        )
        return subprocess.CompletedProcess(argv, 0, stdout=printed)

    monkeypatch.setattr(subprocess, "run", run)
    facts = process_host.read_process_facts(PID)
    assert facts is not None
    assert facts.command_line == "/opt/bin/ollama serve"
    assert [call[2] for call in seen] == ["command=", "lstart="]
    assert all(call[0] == "ps" and call[-2:] == ["-p", str(PID)] for call in seen)
    # The stamp comes back in English whatever the terminal's language is.
    assert {environment["LC_ALL"] for environment in environments} == {"C"}


def test_ps_failure_reads_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, 1, stdout=b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert process_host.read_process_facts(PID) is None


def test_the_start_time_ps_prints_is_read_back_as_that_local_stamp() -> None:
    """``ps`` prints local wall-clock time, so it has to come back as the same instant."""
    facts = process_host.parse_process_facts("/opt/bin/ollama serve Sat Oct 24 08:00:00 2026\n")
    assert facts is not None
    assert facts.command_line == "/opt/bin/ollama serve"
    assert facts.started_at.astimezone().replace(tzinfo=None) == datetime(2026, 10, 24, 8, 0, 0)


@pytest.mark.parametrize(
    "printed",
    [
        "",
        "   \n",
        "/opt/bin/ollama serve",
        "/opt/bin/ollama serve Sat Oct 24 08:00:00",
        "/opt/bin/ollama serve Sat Xxx 24 08:00:00 2026",
        "/opt/bin/ollama serve Sat Oct 24 08:00 2026",
    ],
)
def test_a_line_with_no_readable_stamp_is_not_an_identity(printed: str) -> None:
    assert process_host.parse_process_facts(printed) is None


def test_a_launch_is_recognised_by_what_its_handle_recorded(tmp_path: Path) -> None:
    """The handle alone must be enough: its argv and its own stamp are what ``ps`` is held to."""
    launcher, _ = _host(tmp_path)
    handle = launcher.start("http://127.0.0.1:11434")
    local = handle.started_at.astimezone()
    printed = (
        f"{' '.join(handle.argv)} {_DAYS[local.weekday()]} {_MONTHS[local.month - 1]} "
        f"{local.day:2d} {local:%H:%M:%S} {local:%Y}"
    )
    facts = process_host.parse_process_facts(printed)
    assert facts is not None
    recogniser, _ = _host(tmp_path, facts=lambda pid: facts)
    assert recogniser.running(handle) is True
