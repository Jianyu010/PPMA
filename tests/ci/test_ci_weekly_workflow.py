"""Offline contract checks for the non-promoting SHA-pinned Weekly lane (#1284)."""

from __future__ import annotations

from pathlib import Path

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"


def _jobs() -> dict:
    """Parse the actual Actions workflow, never invoking GitHub or a model."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict)
    return workflow["jobs"]


def test_weekly_is_pinned_to_authenticated_nightly_not_moving_main() -> None:
    jobs = _jobs()
    audit = jobs["audit"]
    weekly = jobs["weekly"]
    assert audit["outputs"]["sha"] == "${{ steps.select.outputs.sha }}"
    assert "latest_proven_nightly" in next(
        step["run"] for step in audit["steps"] if step.get("id") == "select"
    )
    assert weekly["needs"] == "audit"
    assert "needs.audit.result == 'success'" in weekly["if"]
    assert weekly["env"]["CANDIDATE_SHA"] == "${{ needs.audit.outputs.sha }}"
    fetch = next(step["run"] for step in weekly["steps"] if step.get("id") == "tree")
    assert "tarball/$CANDIDATE_SHA" in fetch
    assert "tarball/main" not in fetch
    assert "--config -" in fetch  # token stays out of curl argv


def test_weekly_executes_full_gate_and_fails_closed_without_scenario_runner() -> None:
    weekly = _jobs()["weekly"]
    steps = {step.get("id"): step for step in weekly["steps"] if step.get("id")}
    assert steps["check"]["run"] == "make check"
    assert "python -m tests.scenarios run --tier weekly" in steps["scenarios"]["run"]
    assert "make soak" in steps["soak"]["run"]
    assert "make live" in steps["live"]["run"]
    assert "steps.scenarios.outcome == 'success'" in steps["soak"]["if"]
    assert "steps.scenarios.outcome == 'success'" in steps["live"]["if"]
    for name in ("check", "scenarios", "soak", "live"):
        assert steps[name].get("continue-on-error") is not True
    # #1285 currently only supports check/index: a missing runner must fail,
    # rather than converting documented cases into a false Weekly PASS.
    assert "run" not in ("check", "index")


def test_report_cannot_write_tags_or_authorize_release() -> None:
    weekly = _jobs()["weekly"]
    assert weekly["permissions"] == {"actions": "read", "contents": "read"}
    assert "contents: write" not in WORKFLOW.read_text(encoding="utf-8")
    report = next(
        step for step in weekly["steps"] if step["name"] == "Write redacted SHA-bound execution receipt"
    )
    assert "always()" in report["if"]
    assert '"state": "BLOCKED"' in report["run"]
    assert '"weekly_checkpoint": "NOT_AUTHORIZED"' in report["run"]
    assert '"stable_release": "NOT_AUTHORIZED"' in report["run"]
    assert "steps.scenarios.outcome" not in report["run"]
    assert "git/refs" not in WORKFLOW.read_text(encoding="utf-8")
    upload = weekly["steps"][-1]
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert upload["with"]["path"] == "${{ runner.temp }}/weekly-execution.json"
