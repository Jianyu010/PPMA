"""The #814 xdist A/B trial measures honestly or fails closed; it never decides the default."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_xdist_ab as subject

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/perf-xdist-ab.yml"


def trial(
    label: str,
    workers: int,
    *,
    exit_code: int = 0,
    cases: int = 3310,
    failures: int = 0,
    skipped: int = 0,
    fingerprint: str | None = "same",
    timed_out: bool = False,
    wall_s: float = 100.0,
    cpu_s: float = 90.0,
    rss: int = 400 * 1024 * 1024,
) -> subject.Trial:
    """A trial result with valid defaults; tests override only the field under test."""
    return subject.Trial(
        label=label,
        workers=workers,
        wall_s=wall_s,
        cpu_user_s=cpu_s,
        cpu_sys_s=0.0,
        peak_rss_bytes=rss,
        exit_code=exit_code,
        timed_out=timed_out,
        junit_cases=cases,
        junit_failures=failures,
        junit_skipped=skipped,
        fingerprint=fingerprint,
        log=f"{label}.log",
    )


def six(workers_fingerprint: dict[int, str], **overrides: Any) -> list[subject.Trial]:
    """One trial per planned run, so a run that does not stop sees the whole plan."""
    return [
        trial(spec.label, spec.workers, fingerprint=workers_fingerprint[spec.workers], **overrides)
        for spec in subject.plan(3)
    ]


class FakeRunner:
    """Replay results in plan order and remember what the trial asked for."""

    def __init__(self, results: list[subject.Trial]) -> None:
        self.results = results
        self.calls: list[tuple[subject.TrialSpec, dict[str, Any]]] = []

    def __call__(self, spec: subject.TrialSpec, **kwargs: Any) -> subject.Trial:
        self.calls.append((spec, kwargs))
        return self.results[len(self.calls) - 1]


class InterruptedRunner(FakeRunner):
    """Return the given results, then deliver the operator's interrupt on the next run."""

    def __init__(self, results: list[subject.Trial]) -> None:
        super().__init__(results)
        self.interrupt_at = len(results) + 1

    def __call__(self, spec: subject.TrialSpec, **kwargs: Any) -> subject.Trial:
        if len(self.calls) + 1 == self.interrupt_at:
            raise KeyboardInterrupt
        return super().__call__(spec, **kwargs)


def junit(
    tmp_path: Path,
    cases: list[tuple[str, str]],
    *,
    hostname: str = "host",
    failing: tuple[tuple[str, str], ...] = (),
    skipping: tuple[tuple[str, str], ...] = (),
) -> Path:
    """Write a JUnit report with the given ``(classname, name)`` cases."""
    body = ""
    for classname, name in cases:
        child = ""
        if (classname, name) in failing:
            child = '<failure message="boom"/>'
        elif (classname, name) in skipping:
            child = "<skipped/>"
        body += (
            f'<testcase classname="{classname}" name="{name}" time="0.1" '
            f'hostname="{hostname}">{child}</testcase>'
        )
    path = tmp_path / f"junit-{hostname}.xml"
    path.write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")
    return path


def test_plan_alternates_ab_ba_ab_for_three_rounds() -> None:
    specs = subject.plan(3)
    assert [(spec.workers, spec.label) for spec in specs] == [
        (1, "r1-a-1w"),
        (2, "r1-b-2w"),
        (2, "r2-a-2w"),
        (1, "r2-b-1w"),
        (1, "r3-a-1w"),
        (2, "r3-b-2w"),
    ]


def test_plan_refuses_fewer_than_three_repetitions() -> None:
    with pytest.raises(ValueError, match="at least 3"):
        subject.plan(2)


def test_sanitized_env_drops_credentials_and_isolates_each_trial() -> None:
    env = subject.sanitized_env(
        {
            "PATH": "/usr/bin",
            "PPMA_LLM_BASE_URL": "http://127.0.0.1:18081/v1",
            "PPMA_LLM_API_KEY": "sk-secret",
            "OPENAI_API_KEY": "sk-secret",
            "GH_TOKEN": "ghs_secret",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
            "PYTEST_ADDOPTS": "-n auto",
        },
        home=Path("/trial/home"),
        tmp=Path("/trial/tmp"),
    )
    assert env["PATH"] == "/usr/bin"
    assert env["PPMA_LLM_BASE_URL"] == "http://127.0.0.1:18081/v1"
    for secret in ("PPMA_LLM_API_KEY", "OPENAI_API_KEY", "GH_TOKEN", "SSH_AUTH_SOCK"):
        assert secret not in env
    assert env["HOME"] == str(Path("/trial/home"))
    assert env["TMPDIR"] == str(Path("/trial/tmp"))
    assert env["PYTEST_ADDOPTS"] == ""
    assert env["XDG_DATA_HOME"].startswith(str(Path("/trial/home")))


def test_fingerprint_ignores_timing_and_hostname_but_not_identity(tmp_path: Path) -> None:
    first = subject.fingerprint_junit(junit(tmp_path, [("a.TestA", "test_one")], hostname="w1"))
    second = subject.fingerprint_junit(junit(tmp_path, [("a.TestA", "test_one")], hostname="w2"))
    assert first is not None
    assert second is not None
    assert first == second

    changed = subject.fingerprint_junit(junit(tmp_path, [("a.TestA", "test_two")], hostname="w1"))
    assert changed is not None
    assert changed.cases == first.cases  # equal counts are not enough
    assert changed.fingerprint != first.fingerprint


def test_fingerprint_ignores_outcomes_but_counts_them(tmp_path: Path) -> None:
    """A flaky pass/fail flip is a failure count, not a different test suite."""
    green = subject.fingerprint_junit(junit(tmp_path, [("a.TestA", "test_one")], hostname="w1"))
    red = subject.fingerprint_junit(
        junit(
            tmp_path,
            [("a.TestA", "test_one")],
            hostname="w1",
            failing=(("a.TestA", "test_one"),),
        )
    )
    assert green is not None
    assert red is not None
    assert red.fingerprint == green.fingerprint
    assert (green.failures, red.failures) == (0, 1)


def test_fingerprint_counts_skips_and_covers_which_test_was_skipped(tmp_path: Path) -> None:
    cases = [("a.TestA", "test_one"), ("a.TestA", "test_two")]
    one = subject.fingerprint_junit(junit(tmp_path, cases, skipping=(("a.TestA", "test_one"),)))
    two = subject.fingerprint_junit(junit(tmp_path, cases, skipping=(("a.TestA", "test_two"),)))
    assert one is not None
    assert two is not None
    assert (one.cases, one.failures, one.skipped) == (2, 0, 1)
    assert one.skipped == two.skipped
    assert one.fingerprint != two.fingerprint, "a skip moving to another test is different work"


def test_missing_or_empty_junit_is_not_a_pass(tmp_path: Path) -> None:
    assert subject.fingerprint_junit(tmp_path / "missing.xml") is None
    parsed = subject.fingerprint_junit(junit(tmp_path, []))
    assert parsed is not None
    assert parsed.cases == 0
    assert "no JUnit cases" in "; ".join(subject.trial_problems([trial("r1-a-1w", 1, cases=0)]))


def test_different_case_sets_fail_closed_despite_equal_counts(tmp_path: Path) -> None:
    runner = FakeRunner(six({1: "one", 2: "two"}))
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert summary["valid"] is False
    assert "different test cases" in "; ".join(summary["problems"])
    # Incomparable coverage does not stop the remaining rounds: the numbers stay worth printing.
    assert len(runner.calls) == 6


def test_a_skip_moving_between_tests_fails_closed(tmp_path: Path) -> None:
    """Equal counts and equal identities are not enough if the skipped case changed."""
    results = six({1: "same", 2: "same"})
    results[1] = trial("r1-b-2w", 2, fingerprint="other", skipped=3)
    runner = FakeRunner(results)
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert "different test cases" in "; ".join(summary["problems"])


def test_a_test_failure_is_reported_without_discarding_the_other_runs(tmp_path: Path) -> None:
    """A flaky suite is a finding, not a reason to lose the whole measurement."""
    results = six({1: "same", 2: "same"})
    results[0] = trial("r1-a-1w", 1, exit_code=1, failures=2, fingerprint="same")
    runner = FakeRunner(results)
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert len(runner.calls) == 6
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert summary["valid"] is False
    assert "r1-a-1w: 2 test case(s) failed" in summary["problems"]
    assert summary["trials"][0]["junit_failures"] == 2


def test_a_timeout_stops_the_trial_instead_of_measuring_into_a_broken_suite(tmp_path: Path) -> None:
    runner = FakeRunner([trial("r1-a-1w", 1, timed_out=True, exit_code=-9)])
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert len(runner.calls) == 1
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert "timed out and was killed" in "; ".join(summary["problems"])
    assert summary["complete"] is False
    assert "only 1 of 6 planned runs finished" in "; ".join(summary["problems"])


def test_an_empty_junit_report_stops_the_trial(tmp_path: Path) -> None:
    """A run that wrote a JUnit file but collected nothing cannot become comparable later."""
    runner = FakeRunner([trial("r1-a-1w", 1, cases=0)])
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert len(runner.calls) == 1
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert "no JUnit cases were written" in "; ".join(summary["problems"])


def test_an_infrastructure_exit_stops_the_trial(tmp_path: Path) -> None:
    runner = FakeRunner([trial("r1-a-1w", 1, exit_code=4)])
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert len(runner.calls) == 1
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert "pytest exited 4" in "; ".join(summary["problems"])


class FakeProcess:
    """A process that times out once, then exits after the kill."""

    pid = 424242
    returncode: int | None = None

    def __init__(self) -> None:
        self.killed = False
        self.waits = 0

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.waits == 1:
            raise subprocess.TimeoutExpired(cmd="pytest", timeout=timeout or 1.0)
        self.returncode = -9
        return -9

    def kill(self) -> None:
        self.killed = True


class FakeSampler:
    """A sampler with a known peak."""

    peak = 12345

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def __enter__(self) -> FakeSampler:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def owned_kill(monkeypatch: pytest.MonkeyPatch, process: Any) -> list[int]:
    """Record the kill instead of signalling a fabricated PID the test does not own."""
    killed: list[int] = []

    def kill_tree(target: Any) -> None:
        killed.append(target.pid)
        target.kill()

    monkeypatch.setattr(subject, "_kill_tree", kill_tree)
    return killed


def test_timeout_kills_the_trial_and_records_an_invalid_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = FakeProcess()
    killed = owned_kill(monkeypatch, process)
    result = subject.run_trial(
        subject.TrialSpec("r1-a-1w", 1),
        repo=tmp_path,
        out=tmp_path / "out",
        timeout_s=1,
        popen=lambda *args, **kwargs: process,
        cpu=lambda: None,
        sampler=FakeSampler,
    )
    assert process.killed is True
    assert killed == [process.pid]
    assert result.timed_out is True
    assert result.exit_code == -9
    assert result.cpu_user_s is None
    assert Path(result.log).is_file()
    assert "no JUnit cases" in "; ".join(subject.trial_problems([result]))


class ExitingProcess:
    """A process that exits cleanly on the first wait."""

    pid = 424242
    returncode: int | None = None

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        return None


class ExitingSampler:
    """A sampler whose last sample lands when it is asked to stop."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.peak = 111

    def __enter__(self) -> ExitingSampler:
        return self

    def __exit__(self, *exc: object) -> None:
        self.peak = 999


def test_peak_is_read_after_the_sampler_stops(tmp_path: Path) -> None:
    """Teardown is often the high point; reading before __exit__ would lose the last sample."""
    result = subject.run_trial(
        subject.TrialSpec("r1-a-1w", 1),
        repo=tmp_path,
        out=tmp_path / "out",
        timeout_s=1,
        popen=lambda *args, **kwargs: ExitingProcess(),
        cpu=lambda: None,
        sampler=ExitingSampler,
    )
    assert result.peak_rss_bytes == 999


class InterruptedProcess:
    """A process whose wait is interrupted by the operator."""

    pid = 424242
    returncode: int | None = None

    def __init__(self) -> None:
        self.killed = False

    def wait(self, timeout: float | None = None) -> int:
        raise KeyboardInterrupt

    def kill(self) -> None:
        self.killed = True


def test_an_interrupt_kills_the_suite_before_it_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = InterruptedProcess()
    killed = owned_kill(monkeypatch, process)
    with pytest.raises(KeyboardInterrupt):
        subject.run_trial(
            subject.TrialSpec("r1-a-1w", 1),
            repo=tmp_path,
            out=tmp_path / "out",
            timeout_s=1,
            popen=lambda *args, **kwargs: process,
            cpu=lambda: None,
            sampler=FakeSampler,
        )
    assert process.killed is True
    assert killed == [process.pid]


def test_an_interrupt_right_after_the_spawn_still_kills_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kill guard must start before the spawn returns, not only at the wait."""
    process = InterruptedProcess()
    killed = owned_kill(monkeypatch, process)

    class InterruptingSampler:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def __enter__(self) -> None:
            raise KeyboardInterrupt

        def __exit__(self, *exc: object) -> None:
            return None

    with pytest.raises(KeyboardInterrupt):
        subject.run_trial(
            subject.TrialSpec("r1-a-1w", 1),
            repo=tmp_path,
            out=tmp_path / "out",
            timeout_s=1,
            popen=lambda *args, **kwargs: process,
            cpu=lambda: None,
            sampler=InterruptingSampler,
        )
    assert process.killed is True
    assert killed == [process.pid]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to route")
def test_sigterm_is_turned_into_the_interrupt_the_harness_already_handles() -> None:
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("only the main thread can install a signal handler")
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt), subject._SignalToInterrupt():
        os.kill(os.getpid(), signal.SIGTERM)
    assert signal.getsignal(signal.SIGTERM) is before, "the previous handler is restored"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM handler")
def test_a_handler_unknown_to_python_is_still_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    """getsignal() returns None for a C-level handler; that must not skip the restore."""
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("only the main thread can install a signal handler")
    installed: list[Any] = []
    monkeypatch.setattr(signal, "getsignal", lambda signum: None)
    monkeypatch.setattr(signal, "signal", lambda signum, handler: installed.append(handler))
    with subject._SignalToInterrupt():
        pass
    # First our interrupt handler, then the default restored in __exit__.
    assert len(installed) == 2
    assert installed[-1] == signal.SIG_DFL


def test_launch_failure_is_a_recorded_failure_not_an_exception(tmp_path: Path) -> None:
    def refuse(*args: Any, **kwargs: Any) -> FakeProcess:
        raise FileNotFoundError("no interpreter")

    stale = tmp_path / "out/trials/r1-a-1w/junit.xml"
    stale.parent.mkdir(parents=True)
    stale.write_text('<testsuite><testcase classname="a" name="old"/></testsuite>')
    result = subject.run_trial(
        subject.TrialSpec("r1-a-1w", 1),
        repo=tmp_path,
        out=tmp_path / "out",
        timeout_s=1,
        popen=refuse,
        cpu=lambda: None,
        sampler=FakeSampler,
    )
    assert result.exit_code == 127
    assert result.junit_cases == 0
    assert result.fingerprint is None, "a stale JUnit file must not mask a failed run"
    assert Path(result.log).read_text(encoding="utf-8").startswith("launch failed")


def test_the_summary_is_replaced_atomically(tmp_path: Path) -> None:
    """A cancel during the rewrite must leave the previous summary, never half a file."""
    subject._write_summary(tmp_path, {"trials": [1]})
    subject._write_summary(tmp_path, {"trials": [1, 2]})
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary == {"trials": [1, 2]}
    assert not (tmp_path / "summary.json.tmp").exists()


def test_the_window_between_runs_is_inside_the_signal_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SIGTERM between runs must unwind through the handler that writes the summary."""
    entered: list[bool] = []

    class Probe:
        def __enter__(self) -> None:
            entered.append(True)

        def __exit__(self, *exc: object) -> None:
            entered.append(False)

    monkeypatch.setattr(subject, "_SignalToInterrupt", Probe)
    results = six({1: "same", 2: "same"})

    def runner(spec: subject.TrialSpec, **kwargs: Any) -> subject.Trial:
        assert entered == [True], "the loop must hold the handler while between-run work runs"
        return results.pop(0)

    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 0
    )
    assert entered[-1] is False, "the previous handler is restored when the loop ends"


def test_an_interrupt_still_writes_the_runs_that_finished(tmp_path: Path) -> None:
    """A cancelled job must keep its evidence, not just the last post-run rewrite."""
    runner = InterruptedRunner([trial("r1-a-1w", 1)])
    with pytest.raises(KeyboardInterrupt):
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert summary["complete"] is False
    assert summary["valid"] is False
    assert [record["label"] for record in summary["trials"]] == ["r1-a-1w"]


def test_an_interrupt_during_the_first_run_leaves_a_summary(tmp_path: Path) -> None:
    runner = InterruptedRunner([])
    with pytest.raises(KeyboardInterrupt):
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert summary["trials"] == []
    assert summary["complete"] is False


def test_valid_runs_report_medians_and_true_ratios(tmp_path: Path) -> None:
    results = [
        trial("r1-a-1w", 1, wall_s=160.0, cpu_s=150.0, rss=400 * 1024 * 1024),
        trial("r1-b-2w", 2, wall_s=100.0, cpu_s=155.0, rss=500 * 1024 * 1024),
        trial("r2-a-2w", 2, wall_s=110.0, cpu_s=165.0, rss=520 * 1024 * 1024),
        trial("r2-b-1w", 1, wall_s=170.0, cpu_s=170.0, rss=420 * 1024 * 1024),
        trial("r3-a-1w", 1, wall_s=180.0, cpu_s=160.0, rss=410 * 1024 * 1024),
        trial("r3-b-2w", 2, wall_s=120.0, cpu_s=160.0, rss=510 * 1024 * 1024),
    ]
    runner = FakeRunner(results)
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            pytest_args=["--durations=30"],
            trial_runner=runner,
            lock=False,
        )
        == 0
    )
    summary = json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))
    assert summary["valid"] is True
    assert summary["complete"] is True
    assert summary["pytest_args"] == ["--durations=30"]
    assert summary["timeout_s"] == 1
    assert summary["aggregate"]["1"]["wall_s"] == 170.0
    assert summary["aggregate"]["2"]["wall_s"] == 110.0
    assert summary["aggregate"]["2"]["cpu_s"] == 160.0
    assert summary["delta_percent"]["wall_s"] == pytest.approx((110.0 / 170.0 - 1) * 100)
    assert summary["delta_percent"]["cpu_s"] == pytest.approx((160.0 / 160.0 - 1) * 100)


def test_require_sha_mismatch_stops_before_measuring(tmp_path: Path) -> None:
    runner = FakeRunner([])
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            require_sha="0" * 40,
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert runner.calls == []


def test_passthrough_arguments_that_change_the_measurement_are_refused(tmp_path: Path) -> None:
    assert subject.unsafe_pytest_args(["--durations=30"]) == []
    assert subject.unsafe_pytest_args(["-n", "4"])
    assert subject.unsafe_pytest_args(["--numprocesses=4"])
    # Attached short options bypass a split-on-"=" name check.
    assert subject.unsafe_pytest_args(["-n4"])
    assert subject.unsafe_pytest_args(["-kfoo"])
    assert subject.unsafe_pytest_args(["-mslow"])
    # The same selection can be changed through configuration instead of -k/-m.
    assert subject.unsafe_pytest_args(["--ignore-glob=*soak*"])
    assert subject.unsafe_pytest_args(["--override-ini=addopts=-k x"])
    assert subject.unsafe_pytest_args(["-o", "addopts=-k x"])
    assert subject.unsafe_pytest_args(["--config-file=alt.ini"])
    assert subject.unsafe_pytest_args(["--rootdir=tests/unit"])
    # xdist's third alias, the distribution mode, and unambiguous abbreviations.
    assert subject.unsafe_pytest_args(["--numproc=4"])
    assert subject.unsafe_pytest_args(["--dist=no"])
    assert subject.unsafe_pytest_args(["--numpro=4"])
    assert subject.unsafe_pytest_args(["--numprocess=4"])
    # The gateway spec sets the worker count too (``--tx=4*popen``).
    assert subject.unsafe_pytest_args(["--tx=4*popen"])
    assert subject.unsafe_pytest_args(["--testenv=3*popen"])
    assert subject.unsafe_pytest_args(["tests/soak"])
    runner = FakeRunner([])
    assert (
        subject.run(
            repo=tmp_path,
            out=tmp_path / "out",
            repetitions=3,
            timeout_s=1,
            pytest_args=["-n", "4"],
            trial_runner=runner,
            lock=False,
        )
        == 1
    )
    assert runner.calls == []


def test_a_relative_out_is_resolved_before_the_harness_and_child_use_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = FakeRunner(six({1: "same", 2: "same"}))
    assert (
        subject.run(
            repo=tmp_path,
            out=Path("out"),
            repetitions=3,
            timeout_s=1,
            trial_runner=runner,
            lock=False,
        )
        == 0
    )
    assert all(call[1]["out"].is_absolute() for call in runner.calls)
    assert (tmp_path / "out" / "summary.json").is_file()


@pytest.mark.skipif(os.name == "nt", reason="POSIX advisory lock; the CI runner is Linux")
def test_a_second_concurrent_trial_is_refused(tmp_path: Path) -> None:
    with (
        subject.TrialLock(directory=tmp_path),
        pytest.raises(subject.MeasurementBusy),
        subject.TrialLock(directory=tmp_path),
    ):
        pass


def test_the_lock_is_machine_wide_not_per_checkout(tmp_path: Path) -> None:
    """Two different checkouts still share the CPU and memory being measured."""
    assert subject.TrialLock(directory=tmp_path).path == tmp_path / "ppma-xdist-ab.lock"


def test_cli_rejects_a_short_trial(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        subject.main(
            ["--repo", str(tmp_path), "--out", str(tmp_path / "out"), "--repetitions", "2"]
        )


def test_cli_refuses_more_rounds_than_the_job_can_cover(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        subject.main(
            ["--repo", str(tmp_path), "--out", str(tmp_path / "out"), "--repetitions", "5"]
        )


def test_manual_perf_job_is_not_a_required_check_and_cannot_alter_defaults() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "name: Perf xdist A/B\n" in source
    assert "on:\n  workflow_dispatch:\n" in source
    assert "pull_request:" not in source
    assert "push:" not in source
    assert "schedule:" not in source
    assert "  measure:\n" in source
    assert "self-hosted, ppma-ci" in source
    # The maximum plan (4 rounds = 8 runs) at up to 600 s must fit inside the job.
    assert "timeout-minutes: 120" in source
    assert "scripts/ci_xdist_ab.py" in source
    assert "--with pytest-xdist==3.8.0" in source
    assert "continue-on-error" not in source
    # The dispatch input must not be substituted into the shell text: a quote in the value
    # would end the quoting and run on the runner. It arrives through the environment.
    assert "REPETITIONS: ${{ inputs.repetitions }}" in source
    assert '"$REPETITIONS"' in source
    run_script = source.split("- name: Perf measure 1 vs 2 xdist workers", 1)[1]
    assert "${{ inputs.repetitions }}" not in run_script.split("run: |", 1)[1]
    # It is manual-only: no Makefile target runs the harness, so the required check keeps its
    # meaning. The suite's own two-worker count is the separate adoption below.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "perf-xdist-ab" not in makefile
    assert "ci_xdist_ab" not in makefile
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "perf-xdist-ab" not in ci
    assert "  check:\n" in ci
    assert "REQUIRED_CHECKS: check,hygiene" in (
        ROOT / ".github/workflows/gate-queue.yml"
    ).read_text(encoding="utf-8")


def test_the_script_never_selects_two_workers_by_default() -> None:
    source = (ROOT / "scripts/ci_xdist_ab.py").read_text(encoding="utf-8")
    assert "-n auto" not in source
    assert "WORKERS = (1, 2)" in source
    # Both counts always run; the report is evidence, not a switch.
    assert "no default worker count was changed" in source


def _check_job(source: str) -> str:
    """The required `check` job only, up to the next two-space YAML key."""
    rest = source.split("\n  check:\n", 1)[1]
    lines = rest.splitlines(keepends=True)
    end = next(
        (
            index
            for index, line in enumerate(lines)
            if line.startswith("  ") and not line.startswith("   ") and line.strip()
        ),
        len(lines),
    )
    return "".join(lines[:end])


def test_the_suite_runs_the_tested_worker_count_and_never_auto() -> None:
    """The trial's result is adopted once, in the target CI also runs."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    # The default is the trial's count on the platform it measured (Linux); every other host
    # stays single-process (see the plan's decision).
    assert "XDIST_ARGS ?= $(if $(filter Linux,$(shell uname -s)),-n 2)" in makefile
    assert "$(RUN) pytest --durations=30 $(XDIST_ARGS)" in makefile
    assert "-n auto" not in makefile
    # The required `check` job runs that target and adds no worker flag of its own, so the
    # count cannot drift between local `make check` and CI (ADR-0010).
    job = _check_job((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert "run: make test" in job
    assert 'PYTEST_ADDOPTS: "--capture=tee-sys"' in job
    # Two workers keep #660's fail-closed guarantee only while the job arms the watchdog; a
    # refactor that drops this variable would otherwise leave the suite hanging to the job limit.
    assert 'PPMA_TEST_TIMEOUT_SECONDS: "180"' in job
    for flag in ("--numprocesses", "--dist", "-n "):
        assert flag not in job, f"the check job must not set {flag!r}; make test owns the count"
    # The pin must stay the wheel the trial measured.
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"pytest-xdist==3.8.0"' in pyproject
    assert "--with pytest-xdist==3.8.0" in WORKFLOW.read_text(encoding="utf-8")


def test_windows_cpu_counter_is_absent_rather_than_zero() -> None:
    if sys.platform == "win32":
        assert subject._child_cpu() is None
