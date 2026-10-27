"""The daily issue report stays read-only on the trusted main-only gate pool (#689)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_daily_queue_is_read_only_and_runs_trusted_main_only() -> None:
    workflow = (ROOT / ".github/workflows/ai-issue-queue.yml").read_text(encoding="utf-8")
    assert 'cron: "0 0 * * *"' in workflow
    assert "runs-on: [self-hosted, ppma-gate]" in workflow
    assert "runs-on: [self-hosted, ppma-ci-cn-hygiene]" not in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "issues: read" in workflow
    assert "contents: read" in workflow
    assert "issues: write" not in workflow
    assert "contents: write" not in workflow
    assert "pull-requests: write" not in workflow
    assert "pull_request_target:" not in workflow
    assert "actions/checkout" not in workflow
    assert "REF: ${{ github.workflow_sha }}" in workflow
    assert "contents/scripts/ci_issue_autonomy.py?ref=$REF" in workflow
    assert "ci_issue_autonomy.py" in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow


def test_agent_instructions_require_the_same_fail_closed_policy() -> None:
    instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "scripts/ci_issue_autonomy.py" in instructions
    assert "Never auto-pick up `blocker`" in instructions
    assert "Recheck immediately before claiming" in instructions


def test_candidate_script_needs_no_checkout_or_sibling_files(tmp_path: Path) -> None:
    fixture = tmp_path / "empty-issues.json"
    fixture.write_text(json.dumps([]), encoding="utf-8")
    staged_script = tmp_path / "ci_issue_autonomy.py"
    shutil.copyfile(ROOT / "scripts/ci_issue_autonomy.py", staged_script)
    result = subprocess.run(
        [
            sys.executable,
            str(staged_script),
            "--repo",
            "Jianyu010/PPMA",
            "--issue-file",
            str(fixture),
            "--format",
            "markdown",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "No eligible issues today." in result.stdout
