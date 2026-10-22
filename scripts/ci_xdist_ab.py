"""A/B the real test suite with one and two pytest-xdist workers, and report true costs (#814).

The trial answers one question with evidence instead of a guess: does a second xdist worker
finish the suite sooner, and what does it cost in CPU seconds and peak memory? It runs the
whole suite (no deselection, no skipped coverage) alternately with one and two workers, at
least three rounds; it measures wall time, child CPU time and sampled peak resident memory of
the whole process tree, and it fingerprints the JUnit cases so a lower wall time cannot come
from quietly running fewer tests.

This is a measurement tool, not a gate: it never changes the default worker count, it is not
part of ``make check``, and its exit status says only whether the trial is trustworthy
(0) or not (1). A faster second worker is not a reason to adopt one; the numbers and the
isolation evidence decide that in the PR and the issue (#814).

Every trial gets its own HOME, temp directory and bytecode cache, and starts from an
environment with credential-shaped variables removed, so two trials cannot share state or
secrets. A trial that times out is killed with its process group and recorded as invalid.

Usage::

    uv run --locked --with pytest-xdist==3.8.0 python scripts/ci_xdist_ab.py \
        --repo . --out .ppma/xdist-ab

Remote runs on the self-hosted runner use the manual ``Perf xdist A/B`` workflow. On Windows
the CPU and peak-memory counters are unavailable (the trial still runs and says so); the
self-hosted runner is Linux, where both are measured.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Protocol

if sys.platform == "win32":  # pragma: no cover - exercised by Windows developers only
    _resource: Any = None
else:  # pragma: no cover - import is platform-specific
    import resource as _resource

ISSUE = 814
SCHEMA = 1
WORKERS = (1, 2)
MIN_REPETITIONS = 3
# Four rounds are eight runs; the workflow's 120-minute job budget covers that at the 600 s
# per-run ceiling. More rounds would be cancelled mid-trial, which is what the cap prevents.
MAX_REPETITIONS = 4
SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH")
RSS_INTERVAL_S = 0.1
# Passthrough arguments that would silently change the measurement's meaning: worker count,
# report path, plugin loading, configuration, or the selected subset of tests.
FORBIDDEN_PYTEST_ARGUMENTS = (
    "-n",
    "--numprocesses",
    "-p",
    "--junitxml",
    "--junit-xml",
    "-k",
    "-m",
    "--maxfail",
    "--lf",
    "--last-failed",
    "--sw",
    "--stepwise",
    "--ignore",
    "--ignore-glob",
    "--deselect",
    "-o",
    "--override-ini",
    "-c",
    "--config-file",
    "--rootdir",
    "--dist",
    "--tx",
    "--testenv",
)
# Short options also accept an attached value (``-n4``, ``-kfoo``, ``-mslow``), which splitting
# on ``=`` does not turn into a known name, so the first two characters are checked too.
FORBIDDEN_SHORT_OPTIONS = ("-n", "-p", "-k", "-m", "-o", "-c")


class MeasurementBusy(RuntimeError):
    """Another A/B trial is measuring on this machine; concurrent runs invalidate both."""


@dataclass(frozen=True)
class TrialSpec:
    """One planned suite run: which round, which half of the pair, and its worker count."""

    label: str
    workers: int


@dataclass(frozen=True)
class Trial:
    """The measured result of one suite run."""

    label: str
    workers: int
    wall_s: float
    cpu_user_s: float | None
    cpu_sys_s: float | None
    peak_rss_bytes: int | None
    exit_code: int
    timed_out: bool
    junit_cases: int
    junit_failures: int
    junit_skipped: int
    fingerprint: str | None
    log: str


class Process(Protocol):
    """The slice of ``subprocess.Popen`` the trial uses, so tests can substitute one."""

    pid: int
    returncode: int | None

    def wait(self, timeout: float | None = None) -> int: ...

    def kill(self) -> None: ...


PopenFactory = Callable[..., Process]
TrialRunner = Callable[..., Trial]


def plan(repetitions: int) -> list[TrialSpec]:
    """Alternate AB, BA, AB, … so drift and warm-up hit both worker counts equally."""
    if repetitions < MIN_REPETITIONS:
        raise ValueError(f"an A/B trial needs at least {MIN_REPETITIONS} repetitions")
    specs: list[TrialSpec] = []
    for round_number in range(1, repetitions + 1):
        first, second = WORKERS if round_number % 2 else tuple(reversed(WORKERS))
        for half, workers in (("a", first), ("b", second)):
            specs.append(TrialSpec(f"r{round_number}-{half}-{workers}w", workers))
    return specs


def unsafe_pytest_args(args: Sequence[str]) -> list[str]:
    """Why these passthrough arguments would make the measurement mean something else.

    ``--pytest-arg`` exists for things like ``--durations=30``. It must not be able to turn the
    two-worker run into a four-worker run, move the JUnit report, or select a subset: the
    summary would still say "1 vs 2 workers, whole suite" and nothing would flag the lie.
    """
    problems: list[str] = []
    for arg in args:
        name = arg.split("=", 1)[0]
        if name in FORBIDDEN_PYTEST_ARGUMENTS:
            problems.append(f"{name} would change what the trial measures")
        elif name.startswith("--") and any(
            option.startswith(name)
            for option in FORBIDDEN_PYTEST_ARGUMENTS
            if option.startswith("--")
        ):
            # git-style long-option abbreviations: ``--numpro`` is still ``--numprocesses``.
            problems.append(f"{name} abbreviates an option that would change the measurement")
        elif (
            arg.startswith("-") and not arg.startswith("--") and arg[:2] in FORBIDDEN_SHORT_OPTIONS
        ):
            problems.append(f"{arg[:2]} in {arg!r} would change what the trial measures")
        elif not arg.startswith("-"):
            problems.append(f"{arg!r} selects a subset instead of the whole suite")
    return problems


def sanitized_env(environ: Mapping[str, str], *, home: Path, tmp: Path) -> dict[str, str]:
    """Copy the environment without credential-shaped variables, isolated to this trial."""
    env = {
        name: value
        for name, value in environ.items()
        if not any(marker in name.upper() for marker in SECRET_MARKERS)
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "TMPDIR": str(tmp),
            "TEMP": str(tmp),
            "TMP": str(tmp),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "PYTHONPYCACHEPREFIX": str(home / ".pycache"),
            # A trial must not inherit a host session's pytest selection or capture settings.
            "PYTEST_ADDOPTS": "",
        }
    )
    return env


@dataclass(frozen=True)
class JunitReport:
    """What one JUnit file proves about coverage, separate from whether tests passed."""

    cases: int
    failures: int
    skipped: int
    fingerprint: str


def fingerprint_junit(path: Path) -> JunitReport | None:
    """Return the case identities, failure/skip counts and their digest, or ``None``.

    The digest covers identities and whether each ran or was skipped. A flaky pass/fail flip
    must not make two runs look like different coverage; the exit status and the failure count
    carry that signal instead. A skip moving from one test to another must, though: the two
    runs then did different work even though the case set and the skip count match.
    """
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    identities: list[tuple[str, str, bool]] = []
    failures = 0
    skipped = 0
    for case in root.iter("testcase"):
        failure = False
        skip = False
        for child in case:
            if child.tag in {"failure", "error"}:
                failure = True
                break
            if child.tag == "skipped":
                skip = True
                break
        failures += failure
        skipped += skip
        identities.append((case.get("classname", ""), case.get("name", ""), skip))
    identities.sort()
    canonical = json.dumps(identities, ensure_ascii=True, separators=(",", ":"))
    return JunitReport(
        cases=len(identities),
        failures=failures,
        skipped=skipped,
        fingerprint=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def _child_cpu() -> tuple[float, float] | None:
    """Cumulative user and system CPU seconds of reaped children (POSIX only)."""
    if _resource is None:
        return None
    usage = _resource.getrusage(_resource.RUSAGE_CHILDREN)
    return float(usage.ru_utime), float(usage.ru_stime)


def _read_children(pid: int) -> list[int]:
    """Children of ``pid`` from Linux procfs; empty when procfs is not available."""
    try:
        text = Path(f"/proc/{pid}/task/{pid}/children").read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return []
    children: list[int] = []
    for token in text.split():
        try:
            children.append(int(token))
        except ValueError:
            continue
    return children


def _process_rss(pid: int) -> int | None:
    """Resident bytes of one process from Linux procfs, or ``None`` when it is gone.

    Prefer ``smaps_rollup``'s PSS: summing VmRSS across a tree counts every shared library and
    copy-on-write page once per process, which inflates the two-worker tree over the one-worker
    tree by roughly one interpreter's worth of shared memory. Where the kernel does not expose
    ``smaps_rollup``, fall back to VmRSS and accept that bias.
    """
    for name, field in (("smaps_rollup", "Pss:"), ("status", "VmRSS:")):
        try:
            text = Path(f"/proc/{pid}/{name}").read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith(field):
                fields = line.split()
                try:
                    return int(fields[1]) * 1024
                except (IndexError, ValueError):
                    return None
    return None


def tree_rss(pid: int) -> int | None:
    """Sum the resident bytes of a process tree, or ``None`` when nothing can be read."""
    total = 0
    seen: set[int] = set()
    stack = [pid]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        rss = _process_rss(current)
        if rss is None:
            continue
        total += rss
        stack.extend(_read_children(current))
    return total or None


class RssSampler:
    """Sample the process tree's resident bytes in the background and keep the peak."""

    def __init__(
        self,
        pid: int,
        *,
        interval_s: float = RSS_INTERVAL_S,
        sample: Callable[[int], int | None] = tree_rss,
    ) -> None:
        self._pid = pid
        self._interval_s = interval_s
        self._sample = sample
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="rss-sampler", daemon=True)
        self.peak: int | None = None

    def _run(self) -> None:
        while not self._stop.is_set():
            value = self._sample(self._pid)
            if value is not None:
                self.peak = value if self.peak is None else max(self.peak, value)
            self._stop.wait(self._interval_s)

    def __enter__(self) -> RssSampler:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def _kill_tree(process: Process) -> None:
    """Kill the trial and every child it left behind (xdist starts one per worker)."""
    # ``killpg``/``getpgid`` exist only on POSIX; getattr keeps mypy strict happy on Windows
    # (where this branch is never taken) and keeps the import surface stdlib-only.
    killpg = getattr(os, "killpg", None)
    getpgid = getattr(os, "getpgid", None)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    if os.name == "nt":  # pragma: no cover - exercised on Windows only
        # Popen.kill stops the pytest master only; xdist workers would keep running the suite.
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
        process.kill()
        return
    if killpg is None or getpgid is None:  # pragma: no cover - every POSIX Python has both
        process.kill()
        return
    try:
        killpg(getpgid(process.pid), sigkill)
    except (ProcessLookupError, PermissionError):
        process.kill()


class _SignalToInterrupt:
    """Turn SIGTERM into ``KeyboardInterrupt`` while a detached suite is running.

    POSIX terminates on SIGTERM without raising, so a cancelled CI job (or ``kill``) would take
    the harness down and leave the new-session pytest tree running after the advisory lock is
    released. Routing SIGTERM through the same ``BaseException`` path as Ctrl-C means the child
    is killed first. Only the main thread may install a handler, and Windows has no SIGTERM to
    catch, so in both cases this is a no-op.
    """

    def __init__(self) -> None:
        self._installed = False
        self._previous: Any = None

    def __enter__(self) -> None:
        if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
            return
        self._previous = signal.getsignal(signal.SIGTERM)

        def _interrupt(signum: int, frame: Any) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, _interrupt)
        # Separate from ``_previous``: getsignal() returns None for a handler installed outside
        # Python, and that is still a handler this context installed over and must put back.
        self._installed = True

    def __exit__(self, *exc: object) -> None:
        if self._installed:
            previous = signal.SIG_DFL if self._previous is None else self._previous
            signal.signal(signal.SIGTERM, previous)
            self._installed = False
            self._previous = None


def _git_head(repo: Path) -> str | None:
    """The checkout's HEAD, or ``None`` for the CI tarball (no ``.git``, by design, #518)."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = result.stdout.strip()
    return head if result.returncode == 0 and head else None


def run_trial(
    spec: TrialSpec,
    *,
    repo: Path,
    out: Path,
    timeout_s: float,
    pytest_args: Sequence[str] = (),
    python: str = sys.executable,
    popen: PopenFactory = subprocess.Popen,
    cpu: Callable[[], tuple[float, float] | None] = _child_cpu,
    sampler: Callable[[int], Any] = RssSampler,
) -> Trial:
    """Run the whole suite once, isolated, bounded, and with true cost measurements."""
    trial_dir = out / "trials" / spec.label
    # Start clean: a re-used --out must never let a stale JUnit file or cache make an invalid
    # run look valid.
    shutil.rmtree(trial_dir, ignore_errors=True)
    home = trial_dir / "home"
    tmp = trial_dir / "tmp"
    for path in (home, tmp):
        path.mkdir(parents=True, exist_ok=True)
    junit = trial_dir / "junit.xml"
    log_path = trial_dir / "pytest.log"
    command = [
        python,
        "-m",
        "pytest",
        "-p",
        "xdist",
        "-n",
        str(spec.workers),
        f"--junitxml={junit}",
        *pytest_args,
    ]
    before = cpu()
    started = time.monotonic()
    timed_out = False
    process: Process | None = None
    with _SignalToInterrupt(), log_path.open("wb") as log:
        # The kill guard starts before the spawn: a signal delivered inside Popen, or between it
        # returning and the wait, would otherwise raise out of run_trial with no kill, and the
        # detached pytest tree would outlive the harness.
        try:
            try:
                process = popen(
                    command,
                    cwd=repo,
                    env=sanitized_env(os.environ, home=home, tmp=tmp),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=(os.name != "nt"),
                )
            except OSError as exc:
                log.write(f"launch failed: {type(exc).__name__}\n".encode())
                return Trial(
                    label=spec.label,
                    workers=spec.workers,
                    wall_s=time.monotonic() - started,
                    cpu_user_s=None,
                    cpu_sys_s=None,
                    peak_rss_bytes=None,
                    exit_code=127,
                    timed_out=False,
                    junit_cases=0,
                    junit_failures=0,
                    junit_skipped=0,
                    fingerprint=None,
                    log=str(log_path),
                )
            with sampler(process.pid) as rss:
                try:
                    exit_code = process.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _kill_tree(process)
                    try:
                        exit_code = process.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        exit_code = -int(getattr(signal, "SIGKILL", signal.SIGTERM))
        except BaseException:
            # Ctrl-C or SIGTERM of the harness: the detached suite would otherwise outlive us
            # and keep the machine busy after the advisory lock is released.
            if process is not None:
                _kill_tree(process)
                with contextlib.suppress(Exception):
                    process.wait(timeout=30)
            raise
        # Read the peak after the sampler has stopped: teardown is often the memory high point,
        # and the last sample must be part of the measurement.
        peak = rss.peak
    wall = time.monotonic() - started
    after = cpu()
    cpu_user: float | None = None
    cpu_sys: float | None = None
    if before is not None and after is not None:
        cpu_user = max(0.0, after[0] - before[0])
        cpu_sys = max(0.0, after[1] - before[1])
    parsed = fingerprint_junit(junit)
    return Trial(
        label=spec.label,
        workers=spec.workers,
        wall_s=wall,
        cpu_user_s=cpu_user,
        cpu_sys_s=cpu_sys,
        peak_rss_bytes=peak,
        exit_code=exit_code,
        timed_out=timed_out,
        junit_cases=parsed.cases if parsed is not None else 0,
        junit_failures=parsed.failures if parsed is not None else 0,
        junit_skipped=parsed.skipped if parsed is not None else 0,
        fingerprint=parsed.fingerprint if parsed is not None else None,
        log=str(log_path),
    )


def trial_problems(trials: Sequence[Trial]) -> list[str]:
    """Every reason the measurements cannot be trusted; empty means valid."""
    problems: list[str] = []
    for trial in trials:
        if trial.timed_out:
            problems.append(f"{trial.label}: timed out and was killed")
        if trial.junit_cases == 0 or trial.fingerprint is None:
            problems.append(f"{trial.label}: no JUnit cases were written")
        elif trial.junit_failures:
            # Not fatal to the measurement: pytest keeps going, so the timing stays useful. It is
            # fatal to adoption, and the number belongs in the report rather than under "exit 1".
            problems.append(f"{trial.label}: {trial.junit_failures} test case(s) failed")
        elif trial.exit_code != 0:
            problems.append(f"{trial.label}: pytest exited {trial.exit_code}")
    fingerprints = {trial.fingerprint for trial in trials if trial.fingerprint is not None}
    if len(fingerprints) > 1:
        problems.append(
            "the trials ran different test cases (or skipped different ones): "
            "the worker counts are not comparable"
        )
    return problems


def stops_trial(trial: Trial) -> bool:
    """Whether the next run would tell us nothing new.

    A test failure inside a completed run is data: the suite finished, the wall time is real, and
    continuing the remaining rounds still prices both worker counts. A timeout, an infrastructure
    exit (anything but 0 or 1) or a run with no report means the rest would only repeat the
    breakage, so the trial stops and keeps what it has.
    """
    return (
        trial.timed_out
        or trial.exit_code not in (0, 1)
        or trial.junit_cases == 0
        or trial.fingerprint is None
    )


def _median(values: Sequence[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return statistics.median(present) if present else None


def aggregate(trials: Sequence[Trial]) -> dict[str, dict[str, float | int | None]]:
    """Median wall, CPU and peak RSS per worker count."""
    summary: dict[str, dict[str, float | int | None]] = {}
    for workers in WORKERS:
        runs = [trial for trial in trials if trial.workers == workers]
        if not runs:
            continue
        cpu = [
            trial.cpu_user_s + trial.cpu_sys_s
            for trial in runs
            if trial.cpu_user_s is not None and trial.cpu_sys_s is not None
        ]
        summary[str(workers)] = {
            "runs": len(runs),
            "wall_s": _median([trial.wall_s for trial in runs]),
            "cpu_s": _median(cpu),
            "peak_rss_bytes": _median(
                [
                    float(trial.peak_rss_bytes) if trial.peak_rss_bytes is not None else None
                    for trial in runs
                ]
            ),
        }
    return summary


def deltas(summary: Mapping[str, Mapping[str, float | int | None]]) -> dict[str, float | None]:
    """Percent change from one worker to two for each measured dimension."""
    one = summary.get("1", {})
    two = summary.get("2", {})
    changes: dict[str, float | None] = {}
    for key in ("wall_s", "cpu_s", "peak_rss_bytes"):
        base, candidate = one.get(key), two.get(key)
        if isinstance(base, (int, float)) and isinstance(candidate, (int, float)) and base:
            changes[key] = (float(candidate) / float(base) - 1.0) * 100.0
        else:
            changes[key] = None
    return changes


def _print_report(
    trials: Sequence[Trial],
    summary: Mapping[str, Mapping[str, float | int | None]],
    changes: Mapping[str, float | None],
    problems: Sequence[str],
) -> None:
    print(f"#814 pytest xdist A/B — {len(trials)} suite runs")
    print(
        f"{'run':<10}{'workers':>8}{'wall s':>10}{'cpu s':>10}"
        f"{'peak MB':>10}{'failed':>7}{'exit':>6}"
    )
    for trial in trials:
        cpu = (
            trial.cpu_user_s + trial.cpu_sys_s
            if trial.cpu_user_s is not None and trial.cpu_sys_s is not None
            else None
        )
        rss = trial.peak_rss_bytes / (1024 * 1024) if trial.peak_rss_bytes is not None else None
        print(
            f"{trial.label:<10}{trial.workers:>8}{trial.wall_s:>10.1f}"
            f"{_fmt(cpu):>10}{_fmt(rss):>10}{trial.junit_failures:>7}{trial.exit_code:>6}"
        )

    for workers in WORKERS:
        measures = summary.get(str(workers))
        if measures is None:
            continue
        print(
            f"median {workers}w: wall {_fmt(measures['wall_s'])} s, "
            f"cpu {_fmt(measures['cpu_s'])} s, "
            f"peak RSS {_fmt(measures['peak_rss_bytes'])} B"
        )
    if changes.get("wall_s") is not None:
        print(
            "delta (2w vs 1w): "
            f"wall {changes['wall_s']:+.1f}%, "
            f"cpu {_fmt(changes.get('cpu_s'), signed=True)}%, "
            f"peak RSS {_fmt(changes.get('peak_rss_bytes'), signed=True)}%"
        )
    if problems:
        print("INVALID: " + "; ".join(problems))
    else:
        print("valid: every run finished green and covered the same test cases")
    print("A measurement, not a gate: no default worker count was changed.")


def _fmt(value: float | int | None, *, digits: int = 1, signed: bool = False) -> str:
    """Render a number or ``n/a`` without pretending an unavailable count is zero."""
    if value is None:
        return "n/a"
    text = f"{float(value):.{digits}f}"
    return f"{float(value):+.{digits}f}" if signed else text


class TrialLock:
    """An advisory machine-wide lock: two concurrent trials would measure each other.

    One lock per machine, not per checkout: two checkouts of any repository still contend for
    the same CPU and memory, so keying the file by repo path would let them distort each other.
    """

    def __init__(self, *, directory: Path | None = None) -> None:
        base = directory if directory is not None else Path(tempfile.gettempdir())
        self.path = base / "ppma-xdist-ab.lock"
        self._file: BinaryIO | None = None

    def __enter__(self) -> TrialLock:
        handle = self.path.open("a+b")
        try:
            # `getattr` with a default, not attribute access: each module's POSIX/Windows-only
            # members are absent from the other platform's typeshed stubs, and mypy checks the
            # branch that will never run there.
            if os.name == "nt":  # pragma: no cover - exercised on Windows only
                import msvcrt

                locking = getattr(msvcrt, "locking", None)
                if locking is None:  # pragma: no cover - every Windows Python has locking
                    handle.close()
                    raise MeasurementBusy("msvcrt.locking is unavailable on this platform")
                handle.seek(0)
                locking(handle.fileno(), getattr(msvcrt, "LK_NBLCK", 0), 1)
            else:
                import fcntl

                flock = getattr(fcntl, "flock", None)
                if flock is None:  # pragma: no cover - every POSIX Python has flock
                    handle.close()
                    raise MeasurementBusy("flock is unavailable on this platform")
                flags = getattr(fcntl, "LOCK_EX", 0) | getattr(fcntl, "LOCK_NB", 0)
                flock(handle.fileno(), flags)
        except OSError as exc:
            handle.close()
            raise MeasurementBusy(f"another A/B trial holds {self.path}") from exc
        self._file = handle
        return self

    def __exit__(self, *exc: object) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def summary_payload(
    *,
    repo: Path,
    head: str | None,
    source_sha: str | None,
    started: str,
    trials: Sequence[Trial],
    planned: int,
    pytest_args: Sequence[str] = (),
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """The evidence so far, honest about whether the trial actually finished."""
    complete = len(trials) == planned
    problems = trial_problems(trials)
    if not complete:
        problems.insert(0, f"only {len(trials)} of {planned} planned runs finished")
    problems = list(dict.fromkeys(problems))
    summary = aggregate(trials)
    return {
        "schema": SCHEMA,
        "issue": ISSUE,
        "repo": str(repo),
        "head": head,
        "source_sha": source_sha,
        "started": started,
        "pytest_args": list(pytest_args),
        "timeout_s": timeout_s,
        "complete": complete,
        "valid": complete and not problems,
        "problems": problems,
        "trials": [asdict(trial) for trial in trials],
        "aggregate": summary,
        "delta_percent": deltas(summary),
    }


def _write_summary(out: Path, payload: Mapping[str, Any]) -> None:
    """Replace summary.json atomically, so a cancel during the write keeps the last one.

    ``write_text`` truncates first; a SIGTERM landing between runs (exactly when a cancelled
    job is likely to arrive) would otherwise leave partial JSON and lose every measurement
    already recorded. ``os.replace`` is atomic on both POSIX and Windows.
    """
    target = out / "summary.json"
    temporary = out / "summary.json.tmp"
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)


def run(
    *,
    repo: Path,
    out: Path,
    repetitions: int,
    timeout_s: float,
    pytest_args: Sequence[str] = (),
    require_sha: str | None = None,
    source_sha: str | None = None,
    trial_runner: TrialRunner = run_trial,
    lock: bool = True,
) -> int:
    """Run the trial, write ``summary.json``, print the report, and fail closed on doubt."""
    specs = plan(repetitions)
    unsafe = unsafe_pytest_args(pytest_args)
    if unsafe:
        print("INVALID: " + "; ".join(unsafe))
        return 1
    # Resolve both once: the harness and the child (cwd=repo) must agree on where JUnit, HOME
    # and temp live, and a relative --out would otherwise mean two different directories.
    repo = repo.resolve()
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    head = _git_head(repo)
    if require_sha is not None and head != require_sha:
        print(f"INVALID: HEAD {head or 'unknown'} does not match --require-sha {require_sha}")
        return 1
    trials: list[Trial] = []
    started = datetime.now(UTC).isoformat(timespec="seconds")
    context = TrialLock() if lock else _NullContext()

    def payload() -> dict[str, Any]:
        return summary_payload(
            repo=repo,
            head=head,
            source_sha=source_sha,
            started=started,
            trials=trials,
            planned=len(specs),
            pytest_args=pytest_args,
            timeout_s=timeout_s,
        )

    try:
        # The outer handler covers the gaps between runs (print, payload, summary write), where a
        # cancelled job is at least as likely to deliver SIGTERM as during a suite run; without
        # it the just-finished run would never reach summary.json.
        with context, _SignalToInterrupt():
            for spec in specs:
                trial = trial_runner(
                    spec,
                    repo=repo,
                    out=out,
                    timeout_s=timeout_s,
                    pytest_args=pytest_args,
                )
                trials.append(trial)
                print(f"{trial.label}: {trial.wall_s:.1f}s exit {trial.exit_code}", flush=True)
                # Rewrite after every run: a cancelled job must still keep what it measured.
                _write_summary(out, payload())
                # A completed run is kept even when tests failed in it: the cost numbers are the
                # point, and the failure is reported against `valid`.
                if stops_trial(trial):
                    break
    except MeasurementBusy as exc:
        print(f"INVALID: {exc}")
        return 1
    except BaseException:
        # Ctrl-C or the SIGTERM of a cancelled job: the interrupted run has no measurement to
        # keep, but the ones that finished must survive (the plan promises complete: false,
        # not "no summary at all").
        with contextlib.suppress(Exception):
            _write_summary(out, payload())
        raise
    result = payload()
    _write_summary(out, result)
    _print_report(trials, result["aggregate"], result["delta_percent"], result["problems"])
    print(f"summary: {out / 'summary.json'}")
    return 0 if result["valid"] else 1


class _NullContext:
    """``lock=False`` for tests and for a caller that already holds the machine."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the CLI and run the trial; 0 means trustworthy evidence, not "two workers won"."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."), help="checkout to measure")
    parser.add_argument("--out", type=Path, required=True, help="directory for logs and summary")
    parser.add_argument(
        "--repetitions",
        type=int,
        default=MIN_REPETITIONS,
        help=(
            f"AB/BA rounds (default {MIN_REPETITIONS}, allowed {MIN_REPETITIONS}-{MAX_REPETITIONS})"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="seconds per suite run before it is killed (default 600)",
    )
    parser.add_argument(
        "--pytest-arg",
        action="append",
        default=[],
        help=(
            "extra pytest argument, repeatable (the full suite is the default); arguments that "
            "change the worker count, JUnit path or selection are refused"
        ),
    )
    parser.add_argument("--require-sha", help="fail unless git HEAD is this commit")
    parser.add_argument(
        "--source-sha",
        help="commit the CI tarball came from; recorded when .git is absent (#518)",
    )
    args = parser.parse_args(argv)
    if args.repetitions < MIN_REPETITIONS:
        parser.error(f"--repetitions must be at least {MIN_REPETITIONS}")
    if args.repetitions > MAX_REPETITIONS:
        parser.error(
            f"--repetitions must be at most {MAX_REPETITIONS}: the job timeout cannot cover "
            "more runs at the per-run ceiling"
        )
    if not (args.repo / "pyproject.toml").is_file():
        parser.error(f"{args.repo} does not look like the PPMA checkout")
    try:
        return run(
            repo=args.repo,
            out=args.out,
            repetitions=args.repetitions,
            timeout_s=args.timeout,
            pytest_args=args.pytest_arg,
            require_sha=args.require_sha,
            source_sha=args.source_sha,
        )
    except ValueError as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
