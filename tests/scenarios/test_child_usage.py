"""Kernel CPU/RSS scenario observations, with timeout and fallback negatives (#1287)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from tests.scenarios.child_usage import wait_with_child_usage
from tests.scenarios.runner import _case_result
from tests.scenarios.schema import load_reservoir


def test_parent_wait4_reports_actual_direct_child_usage_not_child_claims() -> None:
    """A real child allocates memory and burns CPU; its Popen is reaped once."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "buffer = bytearray(4_000_000); sum(i * i for i in range(100_000)); "
            "assert len(buffer) == 4_000_000",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code, metrics = wait_with_child_usage(process, timeout=15)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    assert code == 0
    assert process.returncode == 0
    assert process.poll() == 0
    if sys.platform == "linux" and hasattr(os, "wait4"):
        assert metrics["peak_rss_bytes"] >= 4_000_000
        assert metrics["cpu_active_seconds"] >= 0
        assert set(metrics) == {"peak_rss_bytes", "cpu_active_seconds"}
    else:
        assert metrics == {}


@pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "wait4"),
    reason="Linux wait4 descendant accounting only",
)
def test_wait4_includes_grandchild_waited_for_by_child() -> None:
    """Isolate the wait4 probe from pytest-xdist's high-memory parent process.

    A fork may inherit the test worker's peak RSS before exec, masking the
    difference between small and large descendants on busy CI runners.
    """
    probe = dedent(
        """
        import subprocess
        import sys
        from tests.scenarios.child_usage import wait_with_child_usage

        def peak_rss(script):
            process = subprocess.Popen(
                [sys.executable, "-c", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                code, metrics = wait_with_child_usage(process, timeout=20)
                assert code == 0
                return int(metrics["peak_rss_bytes"])
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)

        descendant_script = (
            "import subprocess, sys; subprocess.run("
            "[sys.executable, '-c', 'buffer = bytearray(64 * 1024 * 1024); "
            "assert len(buffer) == 64 * 1024 * 1024'], check=True)"
        )
        print(peak_rss("pass"), peak_rss(descendant_script))
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        capture_output=True,
        text=True,
        timeout=45,
    )
    direct_rss, waited_descendant_rss = map(int, completed.stdout.split())
    assert waited_descendant_rss - direct_rss >= 24 * 1024 * 1024


def test_timeout_does_not_fabricate_resource_measurements() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(3)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            wait_with_child_usage(process, timeout=0.01)
        assert process.returncode is None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_failing_child_resource_is_observation_not_success() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "raise SystemExit(7)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    code, metrics = wait_with_child_usage(process, timeout=10)
    assert code == 7
    assert process.poll() == 7
    if sys.platform == "linux" and hasattr(os, "wait4"):
        assert "cpu_active_seconds" in metrics
    else:
        assert not metrics


def test_runner_includes_resources_on_real_completed_child_without_claiming_a_release() -> None:
    root = Path(__file__).resolve().parents[2]
    scenario, cases = next(
        pair
        for pair in load_reservoir(root / "tests" / "scenarios")
        if pair[0].id == "missions-lifecycle-control"
    )
    case, digest = next(item for item in cases if item[0].id == "app-forged-control-result")
    observed = _case_result(
        root,
        scenario,
        case,
        digest,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
    )
    assert observed["state"] == "OBSERVED_PASS"
    assert observed["calls_used"] == 0
    assert observed["wall_seconds"] >= 0
    if sys.platform == "linux" and hasattr(os, "wait4"):
        assert observed["resource_measurement_source"] == "linux_wait4_child_waited_descendants"
        assert observed["peak_rss_bytes"] > 0
        assert observed["cpu_active_seconds"] >= 0
        assert "cpu_idle_seconds" not in observed
        assert "rss_growth_bytes" not in observed
        assert "input_tokens" not in observed
    else:
        assert "resource_measurement_source" not in observed
        assert "peak_rss_bytes" not in observed


def test_exit_at_deadline_is_reaped_before_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """The final wait4 closes the last-poll/deadline race (OpenCode F1)."""
    if sys.platform != "linux" or not hasattr(os, "wait4"):
        pytest.skip("Linux wait4 only")

    from threading import Lock
    from types import SimpleNamespace
    from typing import cast

    import tests.scenarios.child_usage as child_usage

    fake = SimpleNamespace(pid=123, args=["fake"], returncode=None, _waitpid_lock=Lock())
    ticks = iter([0.0, 0.0, 1.1])
    waits = iter(
        [
            (0, 0, None),
            (0, 0, None),
            (123, 0, SimpleNamespace(ru_utime=0.1, ru_stime=0.2, ru_maxrss=4096)),
        ]
    )
    monkeypatch.setattr(child_usage, "monotonic", lambda: next(ticks))
    monkeypatch.setattr("tests.scenarios.child_usage.os.wait4", lambda *_args: next(waits))
    monkeypatch.setattr(child_usage, "sleep", lambda _seconds: None)
    if hasattr(os, "pidfd_open"):

        def no_pidfd(_pid: int) -> int:
            raise OSError("unsupported pidfd")

        monkeypatch.setattr("tests.scenarios.child_usage.os.pidfd_open", no_pidfd)

    code, metrics = wait_with_child_usage(cast("subprocess.Popen[bytes]", fake), timeout=1)
    assert code == 0
    assert fake.returncode == 0
    assert metrics["peak_rss_bytes"] == 4096 * 1024


def test_pidfd_avoids_periodic_parent_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supported Linux pidfd notification has no 10-ms polling jitter (F2)."""
    if sys.platform != "linux" or not hasattr(os, "pidfd_open"):
        pytest.skip("Linux pidfd only")
    import tests.scenarios.child_usage as child_usage

    try:
        fd = os.pidfd_open(os.getpid())
    except OSError:
        pytest.skip("kernel pidfd unsupported")
    os.close(fd)

    def forbidden_sleep(_seconds: float) -> None:
        raise AssertionError("pidfd path must not poll using sleep")

    monkeypatch.setattr(child_usage, "sleep", forbidden_sleep)
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(0.05)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code, metrics = wait_with_child_usage(process, timeout=10)
        assert code == 0
        assert metrics["peak_rss_bytes"] > 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_parallel_popen_poll_never_double_reaps_child() -> None:
    """Popen.poll and wait4 share the waitpid lock (F3)."""
    if sys.platform != "linux" or not hasattr(os, "wait4"):
        pytest.skip("Linux wait4 only")
    from threading import Thread

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(0.05)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    watcher = Thread(target=lambda: [process.poll() for _ in range(2000)])
    try:
        watcher.start()
        code, metrics = wait_with_child_usage(process, timeout=10)
        watcher.join(timeout=5)
        assert not watcher.is_alive()
        assert code == 0
        assert process.poll() == 0
        assert not metrics or metrics["peak_rss_bytes"] > 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
