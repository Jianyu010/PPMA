"""The nightly failure issue (scripts/ci_nightly.py, ADR-0021 tier 5)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # dev toolchain provides PyYAML.

import scripts.ci_nightly as nightly
from scripts.ci_nightly import (
    REPORT_LABELS,
    STATE_LABELS,
    TITLE_PREFIX,
    VERIFIED,
    GitHub,
    collect_summaries,
    failed_jobs,
    run,
    update_state,
)

ENV = {"GITHUB_SERVER_URL": "https://gh", "GITHUB_RUN_ID": "9", "GITHUB_SHA": "f00dbeef1234"}
GREEN = {"check": {"result": "success"}, "scenarios": {"result": "success"}}
RED = {"check": {"result": "success"}, "scenarios": {"result": "failure"}}


class FakeGitHub(GitHub):
    """Records calls; ``issue`` is the open nightly-failure issue, ``green`` the last green sha."""

    def __init__(
        self,
        issue: dict[str, Any] | None = None,
        green: str | None = None,
        *,
        state: dict[str, Any] | None = None,
        comments: dict[int, list[str]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.issue, self.green = issue, green
        self.state = state  # the open `nightly/red` state issue (#2067)
        self.comments = comments or {}
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/issues?state=open"):
            if "labels=nightly" in path:
                return [self.state] if self.state else []
            return [self.issue] if self.issue else []
        if method == "GET" and "/comments" in path:
            number = int(path.split("/")[2])
            return [{"body": text} for text in self.comments.get(number, [])]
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
    # #2063: the marker names the red SHA and the run, so the bisect can find this issue.
    assert "<!-- nightly-red: sha=f00dbeef1234 run=9 -->" in body["body"]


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


def _caps(script: str, limit: str, tmp_path: Path, max_calls: str = "120") -> tuple[int, int, int]:
    """Run the caps step's script and read its three caps from ``GITHUB_OUTPUT``."""
    output = tmp_path / f"github-output-{limit}-{max_calls}"
    subprocess.run(
        ["bash", "-c", script],
        env={
            "LIMIT": limit,
            "MAX_CALLS": max_calls,
            "GITHUB_OUTPUT": str(output),
            "PATH": os.environ["PATH"],
        },
        check=True,
    )
    values: dict[str, str] = {}
    for line in output.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return int(values["soak"]), int(values["live"]), int(values["scenarios"])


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
    # live (75 * LIMIT + 1860) / 60 + 20 min rounded up from 84 s, else the guards' 156 min floor;
    # scenarios (MAX_CALLS * LIMIT + 1500) / 60 + 15 min, emitted unclamped because the lane runs
    # on the self-hosted gate runner, not a GitHub-hosted one (#2095 F1, F7, F9).
    expected = {
        "120": (300, 201, 280),
        "600": (720, 801, 1240),  # 72 reserved calls at 600 s need more than a hosted 360-min cap
        "84": (300, 156, 208),  # (75 * 84 + 1860) / 60 is exactly 136, so ceil changes nothing
        "83": (300, 156, 206),
        "180": (300, 276, 400),
        "179": (300, 275, 398),  # (75 * 179 + 1860) / 60 = 254.75: the shell's rounding up matters
        "abc": (300, 201, 280),  # not a positive integer: a warning, then the 120 s default
    }
    for limit, caps in expected.items():
        assert _caps(script, limit, tmp_path) == caps
    # Every live test runs in the live job: 7 x WAIT + 8 x SETTLE (tests/live), plus 20 min of
    # setup, with WAIT = max(240, 5 * limit + 60) and SETTLE = max(600, 5 * limit + 180) seconds.
    for limit_s in (120, 600, 84):
        wait = max(240, 5 * limit_s + 60)
        settle = max(600, 5 * limit_s + 180)
        assert expected[str(limit_s)][1] >= (7 * wait + 8 * settle) / 60 + 20
    # The scenario lane's reserved ceiling is its own `--max-calls`, each call bounded by the
    # per-ask wall: the cap must outlast that plus its setup, with no clamp to cut it short.
    for limit_s in (120, 84, 83):
        assert expected[str(limit_s)][2] >= 120 * limit_s / 60 + 40  # 1500 s + 15 min
    # A different lane cap moves the scenario timeout with it (F7): 72 calls, the nightly tier's
    # three anchors under the nightly retry, is what today's selection reserves.
    assert _caps(script, "120", tmp_path, max_calls="72")[2] == 184
    assert _caps(script, "120", tmp_path, max_calls="abc")[2] == 280  # warned, then 120 calls
    # The three jobs read their caps from the caps job's outputs, not from an expression (#1325).
    assert "needs.caps.outputs" in jobs["soak"]["timeout-minutes"]
    assert "needs.caps.outputs" in jobs["live"]["timeout-minutes"]
    assert "needs.caps.outputs" in jobs["scenarios-live"]["timeout-minutes"]
    assert "caps" in jobs["soak"]["needs"]
    assert "caps" in jobs["live"]["needs"]
    assert "caps" in jobs["scenarios-live"]["needs"]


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
    # soak, live, fake Missions cadence, secondary row (#2102),
    # impact scenario lane (#2095) and preflight (#2098)
    assert source.count("/tarball/$GITHUB_SHA") == 6
    report = source.split("\n  report:\n", 1)[1].split("\n  tag:\n", 1)[0]
    tag = source.split("\n  tag:\n", 1)[1]
    assert tag.count("/contents/scripts/") == 1  # the tag job's scripts, one bounded loop (#1303)
    # The report, findings and bisect scripts are fetched from the contents API, each with its
    # own step and timeout, so one slow fetch cannot redden or starve another (#594 F1/F11, #2063).
    assert report.count("/contents/scripts/") == 3
    # A report that cannot run still says so on the run (#892), but the findings step's own
    # failure must not redden the night (#594).
    assert "failure() || cancelled()" in report
    assert "steps.report.outcome != 'success'" in report


def test_the_scenario_lane_is_evidence_only() -> None:
    """#2095: it earns a baseline first; only the follow-up lets it make a night red."""
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "nightly.yml").read_text())
    lane = workflow["jobs"]["scenarios-live"]
    assert "scenarios-live" not in workflow["jobs"]["report"]["needs"]
    # The last green Nightly's SHA needs `actions: read`; without it the lookup is a 403 and the
    # lane silently falls open to every applicable case, never using the diff it was built for.
    assert lane["permissions"]["actions"] == "read"
    execute = next(
        s for s in lane["steps"] if s.get("name") == "Execute the selected scenario cases"
    )
    assert "--impact" in execute["run"]
    # #2215: the receipt names the lane that asked, not only the tier it selected.
    assert "--lane nightly.yml/scenarios-live" in execute["run"]
    # F4: the summary names the backend it actually drove, not the openai-compat default.
    assert "backend $BACKEND" in execute["run"]
    # F2: an input the lane is built to do without must never redden the night on its own.
    prepare = next(
        s for s in lane["steps"] if s.get("name", "").startswith("Prepare the selection")
    )
    assert prepare["continue-on-error"] is True
    # F5: a persistent runner's PYTHONPATH must not shadow the fetched tree in any step.
    for step in lane["steps"]:
        if "scripts.ci_nightly_scenarios" in step.get("run", "") or "ci_scenario_select" in (
            step.get("run") or ""
        ):
            assert "env -u PYTHONPATH -u PYTHONSAFEPATH" in step["run"], step.get("name")


# #2067: the red-streak state issue. A red scheduled night raises the streak; only a green full
# night (check, soak and live ran and passed) closes it, or a hand-run green with the marker.
NIGHT_ENV = {**ENV, "GITHUB_EVENT_NAME": "workflow_dispatch", "NIGHT": "true"}
HAND_ENV = {**ENV, "GITHUB_EVENT_NAME": "workflow_dispatch", "NIGHT": "false"}
FULL = {
    "check": {"result": "success"},
    "soak": {"result": "success"},
    "live": {"result": "success"},
}


def _full_dir(tmp_path: Path) -> Path:
    for name in ("soak", "live"):
        (tmp_path / name).mkdir(exist_ok=True)
        (tmp_path / name / "summary.md").write_text("ok")
    return tmp_path


def _off_dir(tmp_path: Path) -> Path:
    """A night where soak and live were switched off: their jobs are `success` but ran nothing."""
    (tmp_path / "soak").mkdir(exist_ok=True)
    (tmp_path / "live").mkdir(exist_ok=True)
    return tmp_path


def _state(streak: int, hard: bool = False, run: str = "1") -> dict[str, Any]:
    return {
        "number": 99,
        "title": f"Nightly red streak ({streak})",
        "body": f"<!-- ppma-nightly-state: run={run} streak={streak} hard={1 if hard else 0} -->",
    }


def test_a_red_scheduled_night_opens_the_state_issue(tmp_path: Path) -> None:
    gh = FakeGitHub()
    assert update_state(gh, RED, tmp_path, NIGHT_ENV) == "red; streak 1; state #42"
    ((method, path, body),) = gh.writes()
    assert (method, path) == ("POST", "/issues")
    assert body["title"] == "Nightly red streak (1)"
    assert body["labels"] == STATE_LABELS
    assert "ppma-nightly-state: run=9 streak=1 hard=0" in body["body"]


def test_a_second_red_night_raises_the_streak_on_the_same_issue(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(1))
    assert update_state(gh, RED, tmp_path, NIGHT_ENV) == "red; streak 2; state #99"
    writes = {(m, p): b for m, p, b in gh.writes()}
    assert writes[("PATCH", "/issues/99")]["title"] == "Nightly red streak (2)"
    assert ("POST", "/issues/99/comments") in writes


def test_the_same_run_is_counted_once(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(2, run="9"))
    assert update_state(gh, RED, tmp_path, NIGHT_ENV).startswith("state unchanged")
    assert gh.writes() == []


def test_timed_out_and_startup_failures_are_red(tmp_path: Path) -> None:
    for conclusion in ("timed_out", "startup_failure"):
        gh = FakeGitHub(state=_state(1))
        needs = {**GREEN, "soak": {"result": conclusion}}
        assert "streak 2" in update_state(gh, needs, tmp_path, NIGHT_ENV)


def test_a_cancelled_duplicate_is_not_a_red_night(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(1))
    needs = {"check": {"result": "cancelled"}, "soak": {"result": "cancelled"}}
    assert update_state(gh, needs, tmp_path, NIGHT_ENV).startswith("state unchanged")
    assert gh.writes() == []


def test_a_skipped_night_is_not_red(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(1))
    needs = {"check": {"result": "skipped"}, "soak": {"result": "skipped"}}
    assert update_state(gh, needs, tmp_path, NIGHT_ENV).startswith("state unchanged")


def test_a_hard_red_night_is_marked_for_an_immediate_throttle(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(1))
    needs = {**GREEN, "soak": {"result": "failure"}}
    assert "streak 2" in update_state(gh, needs, tmp_path, NIGHT_ENV)
    body = next(b for m, p, b in gh.writes() if p == "/issues/99")["body"]
    assert "hard=1" in body


def test_a_green_full_night_closes_the_state(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(3, hard=True))
    assert update_state(gh, FULL, _full_dir(tmp_path), NIGHT_ENV) == "green; state #99 closed"
    assert [(m, p) for m, p, _ in gh.writes()] == [
        ("POST", "/issues/99/comments"),
        ("PATCH", "/issues/99"),
    ]


def test_a_green_night_that_did_not_run_soak_and_live_keeps_it_open(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(2))
    assert update_state(gh, {**FULL}, _off_dir(tmp_path), NIGHT_ENV).startswith("state unchanged")
    assert gh.writes() == []


def test_a_hand_run_never_changes_the_streak(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(2))
    needs = {**GREEN, "soak": {"result": "failure"}}
    assert "hand run" in update_state(gh, needs, tmp_path, HAND_ENV)
    assert gh.writes() == []


def test_a_hand_run_green_needs_the_verified_marker(tmp_path: Path) -> None:
    gh = FakeGitHub(state=_state(2))
    assert "verified marker" in update_state(gh, FULL, _full_dir(tmp_path), HAND_ENV)
    gh = FakeGitHub(state=_state(2), comments={99: [VERIFIED]})
    assert update_state(gh, FULL, _full_dir(tmp_path), HAND_ENV) == (
        "green (hand run, verified); state #99 closed"
    )


def test_the_marker_on_the_red_night_issue_also_lifts(tmp_path: Path) -> None:
    gh = FakeGitHub(issue={"number": 5, "title": TITLE_PREFIX + "2026-10-17): soak"})
    gh.state = _state(2)
    gh.comments = {5: [VERIFIED]}
    assert update_state(gh, FULL, _full_dir(tmp_path), HAND_ENV, night_issue=gh.issue) == (
        "green (hand run, verified); state #99 closed"
    )


def test_a_green_hand_run_reads_the_marker_before_it_closes_the_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F1: `run()` closes the report issue, so `main` reads it first."""
    directory = _full_dir(tmp_path)

    class ClosesOnGreen(FakeGitHub):
        """The green night closes the report issue through `run`, as the real script does."""

        def open_issue(self) -> dict[str, Any] | None:
            issue, self.issue = self.issue, None
            return issue

    gh = ClosesOnGreen(
        issue={"number": 5, "title": TITLE_PREFIX + "2026-10-17): soak"},
        state=_state(2),
        comments={5: [VERIFIED]},
    )
    monkeypatch.setattr(nightly, "GitHub", lambda *args, **kwargs: gh)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    for key, value in HAND_ENV.items():
        monkeypatch.setenv(key, value)
    argv = ["--needs", json.dumps(FULL), "--summaries", str(directory)]
    assert nightly.main(argv) == 0
    closed = [
        body for method, path, body in gh.writes() if (method, path) == ("PATCH", "/issues/99")
    ]
    assert closed
    assert closed[0]["state"] == "closed"


def test_a_malformed_state_is_healed_by_the_next_red_night(tmp_path: Path) -> None:
    gh = FakeGitHub(state={"number": 99, "title": "Nightly red streak (?)", "body": "x"})
    assert update_state(gh, RED, tmp_path, NIGHT_ENV) == "red; streak 1; state #99"
    body = next(b for m, p, b in gh.writes() if p == "/issues/99")["body"]
    assert "streak=1" in body
