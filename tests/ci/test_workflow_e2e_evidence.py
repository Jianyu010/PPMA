"""The Stage-B executor stays trusted-main, cold-startable, bounded and non-mutating (#988)."""

from pathlib import Path

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/e2e-evidence.yml"


def test_workflow_is_manual_trusted_main_and_never_pr_code() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert list(parsed[True]) == ["workflow_dispatch"]
    assert parsed["run-name"] == "E2E #${{ inputs.issue }} ${{ inputs.route }}"
    assert "pull_request_target" not in source
    assert "pull_request:" not in source
    assert "github.ref == 'refs/heads/main'" in source
    assert "runs-on: [self-hosted, ppma-gate]" in source
    assert parsed["permissions"] == {"contents": "read"}
    assert "issues: write" not in source
    assert all(
        "${{ runner." not in str(value) for value in parsed["jobs"]["evidence"]["env"].values()
    )
    assert "Define executor-local paths and runner identity" in source


def test_workflow_cold_starts_exact_trusted_source_without_git() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "actions/checkout" not in source
    assert "TESTED_SHA: ${{ github.workflow_sha }}" in source
    assert "contents/scripts/ci_e2e_evidence.py?ref=$TESTED_SHA" in source
    assert "/tarball/$TESTED_SHA" in source
    assert 'cmp "$BOOTSTRAP" "$SOURCE/scripts/ci_e2e_evidence.py"' in source
    assert "astral-sh/setup-uv@v7" in source
    assert "uv python install" in source
    # The clean executor leaves PPMA_UV_LOCK unset, so this still resolves to --locked; the
    # package-mirror runners swap in --frozen, which a hardcoded flag could not do (#1284).
    assert "uv sync ${PPMA_UV_LOCK:---locked}" in source
    assert 'UV_PROJECT_ENVIRONMENT="$RUN_ROOT/.venv"' in source
    assert "Record a bootstrap, source or install block" in source
    assert '--blocked-reason "$reason"' in source


def test_workflow_requires_confirmation_and_bounds_the_real_run() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "RUN_BOUNDED_SYNTHETIC_SOAK" in source
    assert '--max-calls "$MAX_CALLS_INPUT"' in source
    assert "--timeout-seconds 9000" in source
    assert "timeout-minutes: 180" in source
    assert "cancel-in-progress: false" in source
    assert "make soak" not in source  # the fixed command lives in the trusted coordinator
    assert "scripts.ci_e2e_evidence" in source
    assert "--confirm '${{ inputs.confirm_live_spend }}'" not in source
    assert "CONFIRM_INPUT: ${{ inputs.confirm_live_spend }}" in source
    assert "acceptance_fingerprint:" in source
    assert '--acceptance-fingerprint "$FINGERPRINT_INPUT"' in source


def test_workflow_publishes_only_redacted_evidence_not_the_cassette() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert "redacted.log" in source
    assert "receipt.json" in source
    assert "/artifact/soak-report.redacted.json" in source
    upload_paths = parsed["jobs"]["evidence"]["steps"][-2]["with"]["path"]
    assert "soak-*.json" not in upload_paths
    assert "retention-days: 30" in source
    assert "issue_acceptance_verified" not in source  # coordinator fixes it false in code
