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


def test_workflow_is_single_flight_and_never_cancels_a_run() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    concurrency = parsed["concurrency"]
    # A merged PR and its `issues: closed` event can reconcile the same Issue; concurrent runs
    # would race on its summary comment, so every run queues behind one group and none is
    # cancelled (#1317 F3, F4).
    assert concurrency["group"] == "e2e-closure-coordinator"
    assert concurrency["cancel-in-progress"] is False
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "timeout-minutes: 10" in source
    # Stage A's own MAX_PULLS window is 20 pages; a smaller cap would page past the newest
    # pull requests and then trip its safety bound (#1081 F6).
    assert "--max-pages 20" in source
    assert "--max-pages 15" not in source


def test_workflow_ignores_routine_bot_labelling_only() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # Label and triage automation acts as a Bot on routine labelling; those events must not queue
    # sweeps on the pool the gate uses, while a Bot that closes or edits an Issue still counts
    # (#1317 F1, F5).
    assert "github.event.sender.type != 'Bot'" in source
    assert 'contains(fromJSON(\'["labeled", "unlabeled"]\'), github.event.action)' in source


def test_workflow_narrows_a_completed_evidence_run_to_its_issue() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # A workflow_run event has no Issue or pull request payload, so the run's own title is the
    # only thing that scopes the sweep (#1081 F9).
    assert "TARGET_TITLE: ${{ github.event.workflow_run.display_title || '' }}" in source
    assert '--target-title "$TARGET_TITLE"' in source
