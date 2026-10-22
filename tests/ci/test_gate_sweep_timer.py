"""hp-laptop's own timer dispatches the merge-gate sweep every 15 minutes (#943)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "tools/ci"
SCRIPT = CI / "gate-sweep"
SERVICE = CI / "gate-sweep.service"
TIMER = CI / "gate-sweep.timer"


@pytest.mark.skipif(
    os.name == "nt",
    reason="a Windows checkout has no file modes; the mode lives in the git index",
)
def test_the_script_is_executable() -> None:
    assert os.access(SCRIPT, os.X_OK), "git update-index --chmod=+x tools/ci/gate-sweep"


def test_the_script_dispatches_main_only_and_just_the_sweep() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "workflow=gate-queue.yml" in source
    # The dispatch runs the workflow from main, whose auto job holds the trusted rules; `sweep=true`
    # re-evaluates every PR the automatic route posted, and the input never names a PR to merge.
    assert '"$gh_bin" workflow run "$workflow" --repo "$repo" --ref main -f sweep=true' in source
    assert "-f pr=" not in source


def test_one_unfinished_dispatch_is_not_doubled() -> None:
    # A dispatch that never finishes means the ppma-gate runner is down; a new one every 15 minutes
    # would only queue runs behind it. The workflow's own concurrency handles the rest. The check
    # looks at the last five, not only the newest: an older dispatch can still be running.
    source = SCRIPT.read_text(encoding="utf-8")
    assert "--limit 5 --json status" in source
    assert """select(.status != "completed")""" in source
    assert "not queueing another" in source


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="a Windows host's `bash` is WSL and cannot read the checkout",
)
def test_the_script_parses() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_the_timer_replaces_githubs_best_effort_schedule() -> None:
    timer = TIMER.read_text(encoding="utf-8")
    assert "OnCalendar=*:0/15" in timer
    assert "Persistent=true" in timer  # a host that was off still sweeps once after boot
    assert "Unit=gate-sweep.service" in timer
    assert "WantedBy=timers.target" in timer
    service = SERVICE.read_text(encoding="utf-8")
    assert "Type=oneshot" in service
    assert "ExecStart=%h/ppma-ci/gate-sweep" in service  # next to the job-started hook (#624)
    assert "EnvironmentFile=-%h/.config/ppma-ci/gate-sweep.env" in service
    # A user manager has no network-online.target, and `gh` may live in ~/.local/bin or /snap/bin.
    assert "network-online.target" not in service
    assert "Environment=PATH=%h/.local/bin:/usr/local/bin:/snap/bin:/usr/bin:/bin" in service
