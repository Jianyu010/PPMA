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
    assert triggers["workflow_run"]["workflows"] == ["Nightly"]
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
    assert "REF: ${{ github.event.workflow_run.head_sha || github.workflow_sha }}" in source
    assert "contents/scripts/$file?ref=$REF" in source
    assert "ci_api.py ci_e2e_closure.py ci_e2e_reconcile.py" in source
    assert "github.event.pull_request.head" not in source


def test_nightly_evidence_is_compared_against_the_nightly_sha() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    source = WORKFLOW.read_text(encoding="utf-8")
    # A receipt's tested_sha is the Nightly's start commit. Comparing it with this event's later
    # main HEAD marked every fresh PASS STALE, so a workflow_run binds to its triggering run —
    # restricted to main so a non-main Nightly can never supply the trusted SHA (#988 F5).
    assert parsed[True]["workflow_run"]["branches"] == ["main"]
    assert "github.event.workflow_run.head_branch == 'main'" in source
    assert source.count("${{ github.event.workflow_run.head_sha || github.workflow_sha }}") == 2


def test_workflow_runs_on_the_trusted_self_hosted_pool() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # Hosted runners are billing-blocked for this repository (#342); this job runs trusted-main
    # code only, so it belongs on the same never-PR-code pool as the gate (#1081).
    assert parsed["jobs"]["reconcile"]["runs-on"] == ["self-hosted", "ppma-gate"]


def test_workflow_is_single_flight_and_never_cancels_a_run() -> None:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # A merged PR and its `issues: closed` event can reconcile the same state; concurrent runs
    # would race on one Issue's summary comment, so every run queues behind one group and none
    # is cancelled (#1317 F4).
    assert "concurrency" not in parsed
    concurrency = parsed["jobs"]["reconcile"]["concurrency"]
    # Job-level concurrency: a run the job guard skips is never queued into the group, so a
    # routine bot event cannot displace a waiting reconciliation (#1317 F3).
    assert concurrency["group"] == "e2e-closure-coordinator"
    assert concurrency["cancel-in-progress"] is False
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "timeout-minutes: 10" in source
    # Stage A's own MAX_PULLS window is 20 pages; a smaller cap would page past the newest
    # pull requests and then trip its safety bound (#1081 F6).
    assert "--max-pages 20" in source
    assert "--max-pages 15" not in source


def test_every_run_reconciles_the_full_scope() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # GitHub keeps one pending run per concurrency group, so a queued run can be dropped before
    # it starts; narrowing a run to one Issue would then lose that reconciliation. Every run
    # therefore sweeps the same scope, and an unchanged summary is not rewritten (#1317 F3).
    for narrowed in ("--target-issue", "--target-pr", "--target-title", "TARGET_TITLE"):
        assert narrowed not in source
    assert "inputs.issue" not in source
    assert "python3 -m scripts.ci_e2e_reconcile" in source


def test_workflow_fetches_into_a_fresh_per_run_directory() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # The pool is shared: a fixed directory under RUNNER_TEMP could still hold a previous job's
    # scripts, which `python3 -m` would import (#1317 F6).
    assert 'mktemp -d "$RUNNER_TEMP/coordinator.XXXXXX"' in source
    assert "$RUNNER_TEMP/source" not in source
    assert 'cd "$SOURCE_DIR"' in source


def test_workflow_ignores_routine_bot_labelling_only() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    # Label and triage automation acts as a Bot on routine labelling; those events must not queue
    # sweeps on the pool the gate uses, while a Bot that closes or edits an Issue still counts
    # (#1317 F1, F5).
    assert "github.event.sender.type != 'Bot'" in source
    assert 'contains(fromJSON(\'["labeled", "unlabeled"]\'), github.event.action)' in source
