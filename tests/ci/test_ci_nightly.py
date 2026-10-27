"""The nightly failure issue (scripts/ci_nightly.py, ADR-0021 tier 5)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]  # dev toolchain provides PyYAML.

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


def _caps(script: str, limit: str, tmp_path: Path) -> tuple[int, int]:
    """Run the caps step's script with ``LIMIT`` and read soak/live from its ``GITHUB_OUTPUT``."""
    output = tmp_path / f"github-output-{limit}"
    subprocess.run(
        ["bash", "-c", script],
        env={"LIMIT": limit, "GITHUB_OUTPUT": str(output), "PATH": os.environ["PATH"]},
        check=True,
    )
    values: dict[str, str] = {}
    for line in output.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return int(values["soak"]), int(values["live"])


def test_the_nightly_job_caps_outlast_the_guards_inside_them(tmp_path: Path) -> None:
    """#564 F9, F11, F12, F14, F15: each job's cap outlasts every guarded unit it runs.

    The arithmetic is pinned, not only the expression's text: at the 120 s default the soak gets
    300 min (the guards' own floors) and the live job 201; at the 600 s the PR supports they are
    720 and 801. The `caps` job's shell computes them because GitHub expressions have no
    arithmetic (#1325).
    """
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "nightly.yml").read_text())
    jobs = workflow["jobs"]
    script = jobs["caps"]["steps"][0]["run"]
    # The caps formulas (#564 F11, F15, F9, F12, F14): soak 300 min, or LIMIT + 120 from 180 s;
    # live (75 * LIMIT + 1860) / 60 + 20 min rounded up from 84 s, else the guards' 156 min floor.
    expected = {
        "120": (300, 201),
        "600": (720, 801),
        "84": (300, 156),  # (75 * 84 + 1860) / 60 is exactly 136, so ceil changes nothing
        "83": (300, 156),
        "180": (300, 276),
        "179": (300, 275),  # (75 * 179 + 1860) / 60 = 254.75: the shell's rounding up matters
        "abc": (300, 201),  # not a positive integer: a warning, then the 120 s default
    }
    for limit, caps in expected.items():
        assert _caps(script, limit, tmp_path) == caps
    # Every live test runs in the live job: 7 x WAIT + 8 x SETTLE (tests/live), plus 20 min of
    # setup, with WAIT = max(240, 5 * limit + 60) and SETTLE = max(600, 5 * limit + 180) seconds.
    for limit_s in (120, 600, 84):
        wait = max(240, 5 * limit_s + 60)
        settle = max(600, 5 * limit_s + 180)
        assert expected[str(limit_s)][1] >= (7 * wait + 8 * settle) / 60 + 20
    # The two jobs read their caps from the caps job's outputs, not from an expression (#1325).
    assert "needs.caps.outputs" in jobs["soak"]["timeout-minutes"]
    assert "needs.caps.outputs" in jobs["live"]["timeout-minutes"]
    assert "caps" in jobs["soak"]["needs"]
    assert "caps" in jobs["live"]["needs"]


def test_workflow_expressions_have_no_arithmetic() -> None:
    """GitHub rejects the whole workflow file at parse time, so no run starts (#1325).

    Its expressions have no arithmetic operators and no ``max()``, so none of ``+``, ``*``,
    ``/`` or ``max(`` may appear in any ``${{ }}`` in ``.github/workflows/``. A ``-`` is allowed
    only inside identifiers (``ppma-gate``, ``status-summary``, …), so it is not checked.
    """
    root = Path(__file__).resolve().parents[2]
    for path in sorted((root / ".github" / "workflows").glob("*.yml")):
        text = path.read_text()
        for match in re.finditer(r"\$\{\{(.*?)\}\}", text, re.DOTALL):
            expression = re.sub(r"'(?:[^']|'')*'", "", match.group(1))  # drop '...' literals
            for token in ("+", "*", "/", "max("):
                assert token not in expression, (
                    f"{path.name}: {token!r} in {match.group(1)!r} is arithmetic;"
                    " GitHub would reject the whole file (#1325)"
                )


def test_the_soak_job_fetches_the_previous_report_across_runners() -> None:
    """#563: whichever runner wrote last night's report, this night reads it from Actions."""
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "nightly.yml").read_text())
    soak = workflow["jobs"]["soak"]
    assert soak["permissions"]["actions"] == "read"
    steps = soak["steps"]
    names = [item.get("name") for item in steps]
    fetch = next(item for item in steps if item.get("name") == "Previous soak report (Actions)")
    # F5: its own step, token scope and timeout; the model run never sees the token.
    assert fetch["timeout-minutes"] == 5
    assert fetch["continue-on-error"] is True
    assert fetch["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert fetch["env"]["SOAK_MODEL"] == "${{ steps.params.outputs.model }}"
    script = fetch["run"]
    # Run as a module from the repository root: the script imports ``scripts.*``, which a bare
    # path invocation cannot resolve (F1).
    assert "python3 -m scripts.ci_soak_previous" in script
    assert '--agent "$SOAK_AGENT"' in script
    assert '--model "$SOAK_MODEL"' in script
    assert "::warning::could not fetch the previous soak report" in script
    night = next(item for item in steps if item.get("name") == "Soak night (make soak)")
    assert "GH_TOKEN" not in night["env"]
    assert night["env"]["SOAK_MODEL"] == "${{ steps.params.outputs.model }}"
    # Parameters resolve first, the fetch runs before the night, and neither is fatal.
    assert names.index("Soak parameters") < names.index("Previous soak report (Actions)")
    assert names.index("Previous soak report (Actions)") < names.index("Soak night (make soak)")


def test_the_nightly_fetches_no_git() -> None:
    """github.com stalls on hp-laptop while the API works (#892): no job may use a git checkout."""
    root = Path(__file__).resolve().parents[2]
    source = (root / ".github" / "workflows" / "nightly.yml").read_text()
    assert "uses: actions/checkout" not in source
    assert source.count("/tarball/$GITHUB_SHA") == 3  # soak, live and fake Missions cadence
    report = source.split("\n  report:\n", 1)[1].split("\n  tag:\n", 1)[0]
    tag = source.split("\n  tag:\n", 1)[1]
    assert tag.count("/contents/scripts/") == 1  # the tag job's scripts, one bounded loop (#1303)
    # The report and findings scripts are fetched from the contents API, each with its own step
    # and timeout, so one slow fetch cannot redden or starve the other (#594 reviews F1, F11).
    assert report.count("/contents/scripts/") == 2
    # A report that cannot run still says so on the run (#892), but the findings step's own
    # failure must not redden the night (#594).
    assert "failure() || cancelled()" in report
    assert "steps.report.outcome != 'success'" in report
