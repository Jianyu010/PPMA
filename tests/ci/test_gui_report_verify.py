"""The GUI report verifier reads the runner's own evidence layout instead of rebuild (#1284).

The report-only GUI job writes ``cases/v2/<run_id>/attempt-NNNN`` since #1286, and a verifier
that rebuilt the old ``cases/<scenario>/<case>`` path failed every Nightly with a
``FileNotFoundError`` while the report it had just validated said OBSERVED_PASS. These tests run
the workflow's own snippet against a synthetic tree, so the next layout move fails here instead.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "gui-report.yml"
SHA = "a" * 40
RUN = "20261027T181347Z-3888274-b0c4656a"
CANONICAL = (("gui-controls", "web-request-box"), ("gui-controls", "settings-controls"))


def _verify_script() -> str:
    """The verifier exactly as the workflow runs it, minus the heredoc wrapper."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["report"]["steps"]
    run = str(next(step for step in steps if step.get("id") == "verify")["run"])
    marker = "<<'PY'\n"
    start = run.index(marker) + len(marker)
    return run[start : run.index("\nPY\n", start)]


def _tree(tmp_path: Path, slots: list[str]) -> Path:
    """A run root holding one attempt per case, each with both language results."""
    root = tmp_path / ".ppma" / "gui-results" / "scenario-runner"
    plan = [
        (slots[0], *CANONICAL[0]),
        (slots[1], *CANONICAL[1]),
        (slots[2], "missions-delegation", "request-to-reviewed-result"),
    ]
    cases: list[dict[str, Any]] = []
    for slot, scenario, case_id in plan:
        for language in ("en", "zh"):
            target = root / slot / scenario / case_id / language
            target.mkdir(parents=True, exist_ok=True)
            payload = {"status": "PASS", "language": language}
            (target / "result.json").write_text(json.dumps(payload), encoding="utf-8")
        cases.append(
            {
                "scenario_id": scenario,
                "case_id": case_id,
                "state": "OBSERVED_PASS",
                "calls_used": 0,
                "evidence_path": slot,
            }
        )
    report = {
        "candidate_sha": SHA,
        "backend": "fake",
        "observed_calls_used": 0,
        "selected_cases": len(cases),
        "cases": cases,
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "scenario-execution.json").write_text(json.dumps(report), encoding="utf-8")
    return root


def _slots() -> list[str]:
    return [f"cases/v2/{RUN}/attempt-{index:04d}" for index in (1, 2, 3)]


def _run(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _verify_script()],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "CANDIDATE_SHA": SHA},
    )


def test_the_v2_evidence_layout_the_runner_writes_is_accepted(tmp_path: Path) -> None:
    _tree(tmp_path, _slots())
    done = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "GUI_SCENARIO_OBSERVED_ONLY" in done.stdout


def test_a_report_naming_absent_evidence_fails_instead_of_passing(tmp_path: Path) -> None:
    """The old verifier rebuilt a path itself, so a moved layout still looked green."""
    root = _tree(tmp_path, _slots())
    for slot in _slots()[:2]:
        shutil.rmtree(root / slot)
    done = _run(tmp_path)
    assert done.returncode != 0
    assert "FileNotFoundError" in done.stderr or "did not pass" in done.stderr


def test_an_evidence_path_outside_the_run_root_is_refused(tmp_path: Path) -> None:
    root = _tree(tmp_path, _slots())
    report = json.loads((root / "scenario-execution.json").read_text(encoding="utf-8"))
    report["cases"][0]["evidence_path"] = "../../../../etc"
    (root / "scenario-execution.json").write_text(json.dumps(report), encoding="utf-8")
    done = _run(tmp_path)
    assert done.returncode != 0
    assert "escapes the run root" in done.stderr
