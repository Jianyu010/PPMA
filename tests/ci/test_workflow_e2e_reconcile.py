"""The Stage-C workflow executes trusted-main code and can mutate only Issue comments (#988)."""

from pathlib import Path

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/e2e-closure-coordinator.yml"


def test_workflow_has_every_required_reconciliation_trigger() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    triggers = parsed[True]
    assert set(triggers) == {
        "workflow_dispatch",
        "issues",
        "pull_request_target",
        "workflow_run",
        "schedule",
    }
    assert triggers["workflow_run"]["workflows"] == ["E2E evidence"]
    assert "github.event.pull_request.merged == true" in source
    assert "github.event.pull_request.base.ref == 'main'" in source
    assert "github.ref == 'refs/heads/main'" in source


def test_workflow_has_only_the_minimal_write_permission() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    permissions = parsed["permissions"]
    assert permissions["issues"] == "write"
    assert all(value == "read" for name, value in permissions.items() if name != "issues")
    assert "contents: write" not in WORKFLOW.read_text(encoding="utf-8")


def test_workflow_never_checks_out_or_executes_pr_code() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "actions/checkout" not in source
    assert "REF: ${{ github.workflow_sha }}" in source
    assert "contents/scripts/$file?ref=$REF" in source
    assert "ci_api.py ci_e2e_closure.py ci_e2e_reconcile.py" in source
    assert "github.event.pull_request.head" not in source


def test_workflow_runs_on_the_trusted_self_hosted_pool() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # Hosted runners are billing-blocked for this repository (#342); this job runs trusted-main
    # code only, so it belongs on the same never-PR-code pool as the gate (#1081).
    assert parsed["jobs"]["reconcile"]["runs-on"] == ["self-hosted", "ppma-gate"]


def test_workflow_serializes_duplicate_events_and_is_bounded() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "group: e2e-closure-coordinator" in source
    assert "cancel-in-progress: false" in source
    assert "timeout-minutes: 20" in source
    # Stage A's own MAX_PULLS window is 20 pages; a smaller cap would page past the newest
    # pull requests and then trip its safety bound (#1081 F6).
    assert "--max-pages 20" in source
    assert "--max-pages 15" not in source


def test_workflow_narrows_a_completed_evidence_run_to_its_issue() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # A workflow_run event has no Issue or pull request payload, so the run's own title is the
    # only thing that scopes the sweep (#1081 F9).
    assert "TARGET_TITLE: ${{ github.event.workflow_run.display_title || '' }}" in source
    assert '--target-title "$TARGET_TITLE"' in source
