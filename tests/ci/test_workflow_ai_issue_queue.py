"""The daily issue candidate report must not become an AI write or runner trust path (#689)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_daily_queue_is_read_only_and_runs_trusted_main_only() -> None:
    workflow = (ROOT / ".github/workflows/ai-issue-queue.yml").read_text(encoding="utf-8")
    assert 'cron: "0 0 * * *"' in workflow
    assert "runs-on: ubuntu-latest" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "issues: read" in workflow
    assert "contents: read" in workflow
    assert "issues: write" not in workflow
    assert "contents: write" not in workflow
    assert "pull-requests: write" not in workflow
    assert "pull_request_target:" not in workflow
    assert "persist-credentials: false" in workflow
    assert "ci_issue_autonomy.py" in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow


def test_agent_instructions_require_the_same_fail_closed_policy() -> None:
    instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "scripts/ci_issue_autonomy.py" in instructions
    assert "Never auto-pick up `blocker`" in instructions
    assert "Recheck immediately before claiming" in instructions
