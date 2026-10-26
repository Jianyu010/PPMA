"""The Stage-A workflow stays trusted-main, bounded and read-only (#988)."""

from pathlib import Path

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/e2e-closure.yml"


def test_workflow_is_manual_main_only_and_read_only() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert parsed[True] == {"workflow_dispatch": None}
    assert "github.ref == 'refs/heads/main'" in source
    assert "runs-on: [self-hosted, ppma-gate]" in source
    assert "runs-on: [self-hosted, ppma-ci-cn-hygiene]" not in source
    assert parsed["permissions"]
    assert all(value == "read" for value in parsed["permissions"].values())
    assert "issues: write" not in source


def test_workflow_fetches_the_trusted_workflow_sha_without_git() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "actions/checkout" not in source
    assert "REF: ${{ github.workflow_sha }}" in source
    assert "tarball" not in source
    assert "contents/scripts/$file?ref=$REF" in source
    assert "ci_api.py ci_e2e_closure.py" in source
    assert "--connect-timeout 10 --max-time 30" in source
    assert "--retry 2 --retry-delay 2" in source
    assert "curl -sSfL --config -" in source
    assert "Authorization: Bearer %s" in source
    assert 'mkdir -p "$RUNNER_TEMP/source/scripts"' in source


def test_workflow_publishes_both_bounded_reports() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "timeout-minutes: 20" in source
    assert "python3 -m scripts.ci_e2e_closure" in source
    assert "--max-pages 15" in source
    assert "--json-out" in source
    assert "--markdown-out" in source
    assert "actions/upload-artifact@v4" in source
    assert "retention-days: 30" in source
