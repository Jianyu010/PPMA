"""Bounded conformance scheduling keeps all cases and errors visible (#814)."""

from __future__ import annotations

import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_conformance_profiles as subject


class FakeExecutor:
    """No live servers: optional rendezvous proves two profile groups overlap."""

    def __init__(self, *, concurrent: bool = False, fail: tuple[str, str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.barrier = threading.Barrier(2) if concurrent else None
        self.fail = fail

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        script = str(subject.ROOT / "scripts/conformance_serve.py")
        assert command[:2] == [sys.executable, script]
        assert kwargs["cwd"] == subject.ROOT
        assert kwargs["check"] is False
        assert kwargs["text"] is True
        assert kwargs["stderr"] == subprocess.STDOUT
        profile = command[command.index("--profile") + 1]
        auth = command[command.index("--auth") + 1]
        with self.lock:
            self.calls.append((profile, auth))
        if self.barrier is not None and auth == "dev":
            self.barrier.wait(timeout=5)
        rc = 7 if (profile, auth) == self.fail else 0
        return subprocess.CompletedProcess(command, rc, f"{profile}-{auth}: output\n")


def test_bounded_parallelism_runs_all_four_cases(capsys: pytest.CaptureFixture[str]) -> None:
    executor = FakeExecutor(concurrent=True)
    assert subject.run(workers=2, execute=executor) == 0
    assert Counter(executor.calls) == Counter(
        [("fake", "dev"), ("fake", "strict"), ("default", "dev"), ("default", "strict")]
    )
    assert executor.calls.index(("fake", "dev")) < executor.calls.index(("fake", "strict"))
    assert executor.calls.index(("default", "dev")) < executor.calls.index(("default", "strict"))
    stdout = capsys.readouterr().out
    assert stdout.index("=== fake/dev") < stdout.index("=== default/dev")
    assert "fake-strict: output" in stdout
    assert "default-strict: output" in stdout


def test_one_failed_profile_makes_required_check_fail(capsys: pytest.CaptureFixture[str]) -> None:
    executor = FakeExecutor(fail=("fake", "dev"))
    assert subject.run(workers=2, execute=executor) != 0
    assert ("fake", "strict") not in executor.calls
    assert ("default", "dev") in executor.calls
    assert ("default", "strict") in executor.calls
    assert "=== fake/dev: exit 7 ===" in capsys.readouterr().out


def test_launch_failure_does_not_hide_other_profile() -> None:
    calls: list[tuple[str, str]] = []
    lock = threading.Lock()

    def fail_to_launch(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        profile = command[command.index("--profile") + 1]
        auth = command[command.index("--auth") + 1]
        with lock:
            calls.append((profile, auth))
        if profile == "default" and auth == "dev":
            raise OSError("some sensitive OS detail")
        return subprocess.CompletedProcess(command, 0, "ok\n")

    assert subject.run(workers=2, execute=fail_to_launch) != 0
    assert ("fake", "strict") in calls
    assert ("default", "strict") not in calls


def test_single_worker_remains_available_for_diagnostics() -> None:
    executor = FakeExecutor()
    assert subject.run(workers=1, execute=executor) == 0
    assert len(executor.calls) == 4


def test_workflow_still_guards_full_profile_gate() -> None:
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "  check:\n" in workflow
    assert "Conformance profiles (make conformance-profiles)" in workflow
    begin = workflow.index("      - name: Conformance profiles (make conformance-profiles)")
    end = workflow.index("      - name: Contract drift", begin)
    step = workflow[begin:end]
    assert "if: ${{ success() && steps.sync.outcome == 'success' }}" in step
    assert "run: make conformance-profiles" in step
    assert "continue-on-error" not in step
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    assert "conformance-profiles:" in makefile
    assert (
        "check: lint types arch test review-tool-test dashboard-test conformance-profiles"
        in makefile
    )
    assert "$(RUN) python scripts/ci_conformance_profiles.py" in makefile
    assert "conformance-fake:" in makefile
    assert "conformance-default:" in makefile
