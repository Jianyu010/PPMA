"""The nightly failure issue (scripts/ci_nightly.py, ADR-0021 tier 5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.ci_nightly import (
    REPORT_LABELS,
    TITLE_PREFIX,
    GitHub,
    collect_summaries,
    failed_jobs,
    run,
)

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
    assert body["labels"] == REPORT_LABELS
    assert "`scenarios`" in body["body"]
    assert "https://gh/o/r/compare/abc...f00dbeef1234" in body["body"]


def test_a_second_failed_night_comments_instead_of_opening() -> None:
    gh = FakeGitHub(issue={"number": 5, "title": TITLE_PREFIX + "2026-10-17): check"})
    assert run(gh, RED, "", ENV) == "failed; commented on #5"
    assert [(m, p) for m, p, _ in gh.writes()] == [("POST", "/issues/5/comments")]


def test_a_green_night_closes_the_issue() -> None:
    gh = FakeGitHub(issue={"number": 5, "title": TITLE_PREFIX + "2026-10-17): check"})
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
    gh = FakeGitHub(
        issue={"number": 5, "title": TITLE_PREFIX + "2026-10-17): check", "pull_request": {}}
    )
    assert gh.open_issue() is None


def test_summaries_are_collected_and_trimmed(tmp_path: Path) -> None:
    (tmp_path / "scenarios-pinned").mkdir()
    (tmp_path / "scenarios-pinned" / "summary.md").write_text("**Result: FAIL**")
    assert "scenarios-pinned" in collect_summaries(tmp_path)
    assert "**Result: FAIL**" in collect_summaries(tmp_path)
    (tmp_path / "scenarios-pinned" / "summary.md").write_text("x" * 10000)
    assert collect_summaries(tmp_path).endswith("(trimmed)")
    assert collect_summaries(None) == ""


def _timeout_line(source: str, job: str, next_job: str) -> str:
    """The job's own ``timeout-minutes`` line, not a step's."""
    section = source.split(f"\n  {job}:\n", 1)[1].split(f"\n  {next_job}:\n", 1)[0]
    return next(line for line in section.splitlines() if line.startswith("    timeout-minutes:"))


def test_the_nightly_job_caps_outlast_the_guards_inside_them() -> None:
    """#564 F9, F11, F12: each job's cap follows the ask limit its own driver/tests derive from.

    The arithmetic is pinned, not only the expression's text: at the 120 s default the soak keeps
    today's 180 min and the live job gets 98; at the 600 s the PR supports they are 420 and 338.
    """
    root = Path(__file__).resolve().parents[2]
    source = (root / ".github" / "workflows" / "nightly.yml").read_text()
    soak_line = _timeout_line(source, "soak", "live")
    assert soak_line == (
        "    timeout-minutes: ${{ fromJSON(vars.SOAK_LLM_TIMEOUT || '120') / 2 + 120 }}"
    )
    # One phase and its drain are 30 asks at the limit, plus two hours of setup (#564 F11).
    assert [limit / 2 + 120 for limit in (120, 600)] == [180.0, 420.0]
    live_line = _timeout_line(source, "live", "status-summary")
    assert live_line == (
        "    timeout-minutes: ${{ fromJSON(vars.SOAK_LLM_TIMEOUT || '120') / 2 + 38 }}"
    )
    # The longest live test settles six times, each SETTLE = max(600, 5 * limit + 180), plus 20 min
    # of setup; a fixed hour would cut a raised limit's run before its own TimeoutError (#564 F12).
    settle = [max(600, 5 * limit + 180) for limit in (120, 600)]
    assert [6 * seconds / 60 + 20 for seconds in settle] == [98.0, 338.0]
    # Those six settles are what the expression's limit / 2 + 38 says (#564 F12).
    assert [limit / 2 + 38 for limit in (120, 600)] == [6 * s / 60 + 20 for s in settle]
    # GitHub expressions have no max(): a call would fail the whole nightly at evaluation.
    assert "max(" not in soak_line
    assert "max(" not in live_line
    live = source.split("\n  live:\n", 1)[1].split("\n  status-summary:\n", 1)[0]
    assert "timeout-minutes: 60" not in live


def test_the_nightly_fetches_no_git() -> None:
    """github.com stalls on hp-laptop while the API works (#892): no job may use a git checkout."""
    root = Path(__file__).resolve().parents[2]
    source = (root / ".github" / "workflows" / "nightly.yml").read_text()
    assert "uses: actions/checkout" not in source
    assert source.count("/tarball/$GITHUB_SHA") == 2  # soak and live
    report = source.split("\n  report:\n", 1)[1]
    # The report and findings scripts are fetched from the contents API, each with its own step
    # and timeout, so one slow fetch cannot redden or starve the other (#594 reviews F1, F11).
    assert report.count("/contents/scripts/") == 2
    # A report that cannot run still says so on the run (#892), but the findings step's own
    # failure must not redden the night (#594).
    assert "failure() || cancelled()" in report
    assert "steps.report.outcome != 'success'" in report
