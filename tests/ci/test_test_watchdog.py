"""Subprocess regression for the CI per-test hang watchdog (#660)."""

import os
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]


def _run_case(tmp_path: Path, source: str, *, timeout: str) -> subprocess.CompletedProcess[str]:
    test = tmp_path / "test_sample.py"
    test.write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--capture=tee-sys", "-p", "conftest", str(test)],
        cwd=REPO,
        env={**os.environ, "PPMA_TEST_TIMEOUT_SECONDS": timeout},
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )


def test_stalled_test_exits_early_with_name_and_thread_stacks(tmp_path: Path) -> None:
    result = _run_case(tmp_path, "import time\ndef test_hangs(): time.sleep(10)\n", timeout="0.5")
    assert result.returncode == 124, result.stderr
    assert "TIMEOUT after 0.5s" in result.stderr
    assert "test_sample.py::test_hangs" in result.stderr
    assert "Current thread" in result.stderr


def test_fast_test_completes_with_watchdog(tmp_path: Path) -> None:
    result = _run_case(tmp_path, "def test_fast(): assert True\n", timeout="3")
    assert result.returncode == 0, result.stdout + result.stderr
