"""The nightly failure issue (scripts/ci_nightly.py, ADR-0021 tier 5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.ci_nightly import LABEL, GitHub, collect_summaries, failed_jobs, run

ENV = {"GITHUB_SERVER_URL": "https://gh", "GITHUB_RUN_ID": "9", "GITHUB_SHA": "f00dbeef1234"}
GREEN = {"check": {"result": "success"}, "scenarios": {"result": "success"}}
RED = {"check": {"result": "success"}, "scenarios": {"result": "failure"}}


class FakeGitHub(GitHub):
    """Records calls; ``issue`` is the open nightly-failure issue, ``green`` the last green sha."""

    def __init__(self, issue: dict[str, Any] | None = None, green: str | None = None) -> None:
        super().__init__("o/r", "t")
        self.issue, self.green = issue, green
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/issues"):
            return [self.issue] if self.issue else []
        if method == "GET" and "/runs" in path:
            return {"workflow_runs": [{"head_sha": self.green}] if self.green else []}
        if method == "POST" and path == "/issues":
            return {"number": 42}
        return None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] != "GET"]


def test_failed_jobs_lists_everything_not_successful() -> None:
    needs = {**RED, "x": {"result": "cancelled"}, "y": {"result": "skipped"}}
    assert failed_jobs(needs) == ["scenarios", "x", "y"]


def test_a_failed_night_opens_one_issue_with_the_commit_range() -> None:
    gh = FakeGitHub(green="abc")
    assert run(gh, RED, "", ENV) == "failed; opened #42"
    ((method, path, body),) = gh.writes()
    assert (method, path) == ("POST", "/issues")
    assert body["labels"] == [LABEL]
    assert "`scenarios`" in body["body"]
    assert "https://gh/o/r/compare/abc...f00dbeef1234" in body["body"]


def test_a_second_failed_night_comments_instead_of_opening() -> None:
    gh = FakeGitHub(issue={"number": 5})
    assert run(gh, RED, "", ENV) == "failed; commented on #5"
    assert [(m, p) for m, p, _ in gh.writes()] == [("POST", "/issues/5/comments")]


def test_a_green_night_closes_the_issue() -> None:
    gh = FakeGitHub(issue={"number": 5})
    assert run(gh, GREEN, "", ENV) == "green; closed #5"
    assert [(m, p) for m, p, _ in gh.writes()] == [
        ("POST", "/issues/5/comments"),
        ("PATCH", "/issues/5"),
    ]


def test_a_green_night_without_an_issue_writes_nothing() -> None:
    gh = FakeGitHub()
    assert run(gh, GREEN, "", ENV) == "green; no open issue"
    assert gh.writes() == []


def test_pull_requests_with_the_label_are_not_the_issue() -> None:
    gh = FakeGitHub(issue={"number": 5, "pull_request": {}})
    assert gh.open_issue() is None


def test_summaries_are_collected_and_trimmed(tmp_path: Path) -> None:
    (tmp_path / "scenarios-pinned").mkdir()
    (tmp_path / "scenarios-pinned" / "summary.md").write_text("**Result: FAIL**")
    assert "scenarios-pinned" in collect_summaries(tmp_path)
    assert "**Result: FAIL**" in collect_summaries(tmp_path)
    (tmp_path / "scenarios-pinned" / "summary.md").write_text("x" * 10000)
    assert collect_summaries(tmp_path).endswith("(trimmed)")
    assert collect_summaries(None) == ""


def test_retired_nightly_is_not_scheduled_in_github_actions() -> None:
    """Stage one of #342 removes the sole cron job, not local targets or advisory review."""
    root = Path(__file__).resolve().parents[2]
    workflows = root / ".github" / "workflows"
    assert not (workflows / "nightly.yml").exists()
    assert (workflows / "opencode-review.yml").is_file()
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    assert "\nnightly: check" in makefile
    assert "\nsoak:" in makefile
