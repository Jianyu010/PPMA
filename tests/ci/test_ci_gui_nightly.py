"""#1293: offline contract for the synthetic Nightly GUI lane (owner D7)."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
NIGHTLY = ROOT / ".github/workflows/nightly.yml"
GUI = ROOT / ".github/workflows/gui-report.yml"


def _workflow(path: Path) -> dict[str, Any]:
    result = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(result, dict)
    return result


def test_fake_browser_runs_on_real_main_nightly_only() -> None:
    nightly = _workflow(NIGHTLY)
    job = nightly["jobs"]["gui-fake"]
    assert job["needs"] == ["night"]
    condition = job["if"]
    assert "!cancelled()" in condition
    assert "needs.night.outputs.run != 'false'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "github.event_name == 'schedule' || inputs.night" in condition
    assert job["uses"] == "./.github/workflows/gui-report.yml"
    assert job["permissions"] == {"contents": "read"}
    assert job["with"] == {"soft_fail": True}
    # D7 must not depend on the display name of the caller workflow: the caller passes a
    # literal input, and the reusable job reads only that input.
    assert isinstance(job["with"]["soft_fail"], bool)
    assert _workflow(GUI)["jobs"]["report"]["continue-on-error"] == "${{ inputs.soft_fail }}"
    events = NIGHTLY.read_text(encoding="utf-8").split("jobs:", 1)[0]
    assert "pull_request" not in events


def test_fake_browser_evidence_never_promotes_release() -> None:
    nightly = _workflow(NIGHTLY)["jobs"]
    # The synthetic probe is deliberately absent from both existing proof consumers.
    for name in ("report", "tag"):
        assert "gui-fake" not in nightly[name]["needs"]
    assert "gui-fake" not in nightly["check"]["needs"]
    assert nightly["tag"]["permissions"]["contents"] == "write"


def test_manual_report_is_reused_but_remains_strict() -> None:
    gui = _workflow(GUI)
    # PyYAML 1.1 may deserialize the YAML key "on" as the boolean True.
    triggers = next(value for key, value in gui.items() if str(key) in ("on", "True"))
    assert isinstance(triggers, dict)
    assert "workflow_dispatch" in triggers
    assert "workflow_call" in triggers
    job = gui["jobs"]["report"]
    assert job["continue-on-error"] == "${{ inputs.soft_fail }}"
    call_inputs = triggers["workflow_call"]["inputs"]
    assert call_inputs["soft_fail"]["type"] == "boolean"
    assert call_inputs["soft_fail"]["default"] is False
    assert call_inputs["soft_fail"]["required"] is False
    # A bare `workflow_dispatch:` leaves `inputs.soft_fail` unset, so GitHub fails every manual
    # dispatch at creation with no job at all (#1293, first real dispatch). The trigger declares
    # the input too, and the first step refuses a hand run that tries to use it.
    dispatch_input = triggers["workflow_dispatch"]["inputs"]["soft_fail"]
    assert dispatch_input["type"] == "boolean"
    assert dispatch_input["default"] is False
    assert dispatch_input["required"] is False
    assert "github.workflow" not in job["continue-on-error"]
    assert job["runs-on"] == ["self-hosted", "ppma-gate"]
    assert job["timeout-minutes"] == 90
    assert gui["permissions"] == {"contents": "read"}
    steps = job["steps"]
    assert "exit 1" in steps[0]["run"]  # non-main manual dispatch is a hard error.
    assert steps[0]["env"]["SOFT_FAIL"] == "${{ inputs.soft_fail }}"
    assert 'GITHUB_EVENT_NAME" == workflow_dispatch && "$SOFT_FAIL" == true' in steps[0]["run"]
    assert "tarball/$GITHUB_SHA" in steps[1]["run"]  # trusted exact main tree.
    execute = next(step for step in steps if step.get("id") == "execute")
    assert execute.get("continue-on-error") is not True
    canonical = next(step for step in steps if step.get("id") == "canonical")
    assert "--tier weekly --backend fake" in canonical["run"]
    assert "--max-calls 0" in canonical["run"]
    assert canonical["env"]["CANDIDATE_SHA"] == "${{ github.sha }}"
    verifier = next(step for step in steps if step.get("id") == "verify")
    assert verifier["if"] == "always()"
    assert "scenario-execution.json" in verifier["run"]
    assert "zero model calls" in verifier["run"]
    for case in ("web-request-box", "settings-controls"):
        assert case in execute["run"]
    for locale in ("EN/ZH", "fake"):
        assert locale in GUI.read_text(encoding="utf-8")
    assert "PPMA_LLM_API_KEY" not in GUI.read_text(encoding="utf-8")


def test_missing_or_failed_gui_evidence_is_reported_not_passed() -> None:
    steps = _workflow(GUI)["jobs"]["report"]["steps"]
    validate = next(step for step in steps if step.get("id") == "validate")
    upload = next(step for step in steps if step.get("id") == "upload")
    summary = steps[-1]
    assert validate["if"] == "always()"
    assert upload["if"] == "always()"
    assert upload["with"]["if-no-files-found"] == "error"
    assert summary["if"] == "always()"
    assert "BLOCKED/FAIL" in summary["run"]
    assert '"$EXECUTE_OUTCOME" == success' in summary["run"]
    assert '"$VALIDATE_OUTCOME" == success' in summary["run"]
    assert '"$CANONICAL_OUTCOME" == success' in summary["run"]
    assert '"$VERIFY_OUTCOME" == success' in summary["run"]
    assert '"$UPLOAD_OUTCOME" == success' in summary["run"]
    assert "No real-model" in summary["run"]


def test_gui_artifact_stays_out_of_the_nightly_findings_download() -> None:
    """F5: attempt-unique, yet it must not match the soak/live `*-<run-id>-*` pattern."""
    gui_name = next(
        step["with"]["name"]
        for step in _workflow(GUI)["jobs"]["report"]["steps"]
        if step.get("id") == "upload"
    )
    pattern = next(
        step["with"]["pattern"]
        for step in _workflow(NIGHTLY)["jobs"]["report"]["steps"]
        if step.get("uses") == "actions/download-artifact@v4"
    )
    sha, attempt, run_id = "a" * 40, "2", "40306645134"
    rendered = (
        gui_name.replace("${{ github.sha }}", sha)
        .replace("${{ github.run_attempt }}", attempt)
        .replace("${{ github.run_id }}", run_id)
    )
    assert fnmatch.fnmatchcase(rendered, pattern.replace("${{ github.run_id }}", run_id)) is False
    # Still attempt-unique, so a re-run can publish its own evidence.
    assert attempt in rendered
    # F6: the step summary advertises the name that was actually uploaded.
    summary = next(
        step
        for step in _workflow(GUI)["jobs"]["report"]["steps"]
        if "GITHUB_STEP_SUMMARY" in step.get("run", "")
    )
    assert "gui-report-$GITHUB_SHA-$GITHUB_RUN_ATTEMPT-$GITHUB_RUN_ID" in summary["run"]


def test_gui_job_timeout_reserves_artifact_upload_headroom() -> None:
    """A bounded GUI job must outlast step caps and leave room for receipts/artifacts."""
    job = _workflow(GUI)["jobs"]["report"]
    timed_steps = [step["timeout-minutes"] for step in job["steps"] if "timeout-minutes" in step]
    assert job["timeout-minutes"] >= sum(timed_steps) + 20
    verifier = next(step for step in job["steps"] if step.get("id") == "verify")
    assert verifier["run"].count("uv run") == 1


def test_gui_spec_matches_reusable_nightly_contract() -> None:
    """F8: operators must not be sent to a stale manual-only workflow name/cap."""
    spec = (ROOT / "docs/specs/gui-browser-checks.md").read_text(encoding="utf-8")
    assert "GUI controls browser report (manual)" not in spec
    assert "**manual-only**" not in spec
    assert "60-minute outer timeout" not in spec
    assert "90-minute" in spec
    assert "soft_fail" in spec
    assert "gui-fake" in spec
    # F9: PR CI must not be described as a browser-installing path, and the one sentence
    # that says which jobs install the group has to name both of them.
    assert "make check` and the nightly install the default and" not in spec
    assert "PR `make check` installs the default and `dev` groups only" in spec
    assert "gui-report.yml` dispatch and its D7 Nightly `gui-fake` caller" in spec
