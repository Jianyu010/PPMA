"""The alarm for a workflow failure no pull request shows (scripts/ci_workflow_health.py, #2027)."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_workflow_health import (
    ATTEMPTS,
    LABELS,
    PAGE_SIZE,
    TITLE_PREFIX,
    GitHub,
    check,
    closed_body,
    judge,
    marker,
    run_marker,
)

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/workflow-health.yml"
# The daily check, 04:40 UTC.
NOW = datetime(2026, 10, 29, 4, 40, tzinfo=UTC)


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(
    name: str,
    at: datetime,
    *,
    conclusion: str = "success",
    event: str = "schedule",
    status: str = "completed",
    run_id: int = 7,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "name": name,
        "path": f".github/workflows/{name.lower().replace(' ', '-')}.yml",
        "event": event,
        "status": status,
        "conclusion": conclusion if status == "completed" else None,
        "head_branch": "main",
        "html_url": f"https://gh/o/r/actions/runs/{run_id}",
        "created_at": stamp(at - timedelta(minutes=5)),
        "updated_at": stamp(at),
    }


class FakeGitHub(GitHub):
    """Records calls; serves ``runs`` newest first, open ``alarms`` and their ``comments``."""

    def __init__(
        self,
        runs: list[dict[str, Any]],
        alarms: list[dict[str, Any]] | None = None,
        comments: dict[int, list[dict[str, Any]]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.served, self.alarms = runs, alarms or []
        self.threads: dict[int, list[dict[str, Any]]] = comments or {}
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        number = int(path.split("/")[2]) if path.startswith("/issues/") else 0
        if method == "GET" and path.startswith("/actions/runs?"):
            asked = re.search(r"&page=(\d+)", path)
            page = int(asked.group(1)) if asked else 1
            return {"workflow_runs": self.served[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]}
        if method == "GET" and path.startswith("/issues?"):
            return self.alarms
        if method == "GET" and path.endswith("/comments?per_page=100"):
            return self.threads.get(number, [])
        if method == "POST" and path == "/issues":
            created = {
                "number": max([int(a["number"]) for a in self.alarms], default=41) + 1,
                "title": body["title"],
                "body": body["body"],
            }
            self.alarms.append(created)
            return created
        if method == "POST" and path.endswith("/comments"):
            self.threads.setdefault(number, []).append({"body": body["body"]})
            return {"id": len(self.threads[number])}
        if method == "PATCH" and path.startswith("/issues/"):
            self.alarms = [a for a in self.alarms if int(a["number"]) != number]
            return {}
        return None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] != "GET"]


def alarm(number: int, name: str) -> dict[str, Any]:
    return {"number": number, "title": f"{TITLE_PREFIX}{name}"}


# --- what counts as a silent failure


def test_a_green_repository_raises_nothing() -> None:
    gh = FakeGitHub([run("Nightly", NOW - timedelta(hours=3))])
    assert check(gh, NOW).startswith("ok: no workflow failed")
    assert gh.writes() == []


def test_a_failure_no_pull_request_carries_opens_one_issue() -> None:
    gh = FakeGitHub([run("Issue triage", NOW - timedelta(hours=2), conclusion="failure")])
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #42"
    [(method, path, body)] = gh.writes()
    assert (method, path) == ("POST", "/issues")
    assert body["title"] == "Workflow failed outside a PR: Issue triage"
    assert body["labels"] == LABELS == ["source/routine", "type/ci", "priority/high"]
    assert "https://gh/o/r/actions/runs/7" in body["body"]
    assert "| schedule | `main` | failure |" in body["body"]
    assert marker("Issue triage") == "<!-- workflow-health:issue-triage -->"
    assert marker("Issue triage") in body["body"]


@pytest.mark.parametrize(
    ("event", "conclusion"),
    [
        ("pull_request", "failure"),
        ("pull_request_target", "failure"),
        ("merge_group", "failure"),
        ("workflow_call", "failure"),
        ("schedule", "cancelled"),
        ("schedule", "skipped"),
        ("schedule", "stale"),
    ],
)
def test_the_excluded_runs_raise_nothing(event: str, conclusion: str) -> None:
    gh = FakeGitHub(
        [run("Issue triage", NOW - timedelta(hours=2), conclusion=conclusion, event=event)]
    )
    assert check(gh, NOW).startswith("ok")
    assert gh.writes() == []


def test_the_alarm_never_reports_itself() -> None:
    """An alarmer that alarms about itself is one failure away from saying nothing else."""
    gh = FakeGitHub([run("Workflow health", NOW - timedelta(hours=2), conclusion="failure")])
    assert check(gh, NOW).startswith("ok")
    assert gh.writes() == []


def test_a_run_outside_the_window_is_ignored() -> None:
    old = run("Issue triage", NOW - timedelta(hours=27), conclusion="failure")
    assert check(FakeGitHub([old]), NOW).startswith("ok")


def test_a_workflow_whose_name_could_not_be_read_is_alarmed_by_its_file() -> None:
    broken = run("Broken", NOW - timedelta(hours=2), conclusion="startup_failure")
    broken["name"] = None
    gh = FakeGitHub([broken])
    assert check(gh, NOW) == "1 red workflow(s); broken.yml: opened #42"


def test_a_green_run_after_the_failure_leaves_it_alone() -> None:
    """The alarm is "this workflow is red now", not a log of every failure it ever had."""
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(hours=1)),
            run("Issue triage", NOW - timedelta(hours=6), conclusion="failure", run_id=8),
        ]
    )
    assert check(gh, NOW).startswith("ok")
    assert gh.writes() == []


def test_the_newest_run_decides_even_when_it_is_not_the_first_in_the_list() -> None:
    runs = [
        run("Issue triage", NOW - timedelta(hours=1), conclusion="timed_out", run_id=9),
        run("Issue triage", NOW - timedelta(hours=6)),
    ]
    assert judge(runs, NOW)[0].red


def test_a_failure_that_nobody_reran_is_still_reported_on_a_later_check() -> None:
    old = run("Cadence evidence (report-only)", NOW - timedelta(hours=20), conclusion="failure")
    assert (
        check(FakeGitHub([old]), NOW)
        == "1 red workflow(s); Cadence evidence (report-only): opened #42"
    )


INCONCLUSIVE_RESULTS = ["cancelled", "skipped", "stale", "neutral", "action_required"]


@pytest.mark.parametrize("conclusion", INCONCLUSIVE_RESULTS)
def test_an_inconclusive_newest_run_does_not_hide_a_failure(conclusion: str) -> None:
    """#2027 review F1: a cancel is not a green run, so the failure behind it is still reported."""
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(hours=1), conclusion=conclusion, run_id=9),
            run("Issue triage", NOW - timedelta(hours=6), conclusion="failure", run_id=8),
        ]
    )
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #42"


@pytest.mark.parametrize("conclusion", INCONCLUSIVE_RESULTS)
def test_an_inconclusive_run_does_not_close_an_open_alarm(conclusion: str) -> None:
    gh = FakeGitHub(
        [run("Issue triage", NOW - timedelta(hours=1), conclusion=conclusion)],
        alarms=[alarm(5, "Issue triage")],
    )
    assert check(gh, NOW).startswith("ok")
    assert gh.writes() == []


def test_a_green_run_behind_an_inconclusive_one_still_closes_the_alarm() -> None:
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(hours=1), conclusion="cancelled", run_id=9),
            run("Issue triage", NOW - timedelta(hours=3), run_id=8),
        ],
        alarms=[alarm(5, "Issue triage")],
    )
    assert check(gh, NOW) == "0 red workflow(s); Issue triage: closed #5"


# --- a rerun in flight decides for itself


def test_a_rerun_in_flight_delays_the_alarm() -> None:
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(minutes=30), status="in_progress", run_id=9),
            run("Issue triage", NOW - timedelta(hours=2), conclusion="failure"),
        ]
    )
    assert check(gh, NOW) == "ok: a run of Issue triage is still going"
    assert gh.writes() == []


def test_a_run_started_before_the_failure_does_not_delay_anything() -> None:
    """A longer run of another event is not a rerun of this failure."""
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(hours=4), status="in_progress", run_id=9),
            run("Issue triage", NOW - timedelta(hours=2), conclusion="failure"),
        ]
    )
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #42"


def test_a_rerun_in_flight_does_not_close_the_open_alarm() -> None:
    """A green run behind an in-flight rerun is not proof the workflow is green."""
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(minutes=30), status="in_progress", run_id=9),
            run("Issue triage", NOW - timedelta(hours=2)),
        ],
        alarms=[alarm(5, "Issue triage")],
        comments={5: [{"body": "reported"}]},
    )
    assert check(gh, NOW) == "ok: a run of Issue triage is still going"
    assert gh.writes() == []


# --- one issue per workflow, one comment per failing run


def test_an_open_alarm_gets_one_comment_per_failing_run() -> None:
    gh = FakeGitHub(
        [
            run("Issue triage", NOW - timedelta(hours=1), conclusion="failure", run_id=9),
            run("Issue triage", NOW - timedelta(hours=6), conclusion="failure", run_id=8),
        ],
        alarms=[alarm(5, "Issue triage")],
    )
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: already reported in #5, 2 new run(s)"
    assert [path for _, path, _ in gh.writes()] == [
        "/issues/5/comments",
        "/issues/5/comments",
    ]
    bodies = [body["body"] for _, _, body in gh.writes()]
    assert run_marker({"id": 9}) == "<!-- workflow-health-run:9 -->"
    assert run_marker({"id": 9}) in bodies[0]
    # Newest first, so the freshest failure is the one a reader sees at the bottom.
    assert "actions/runs/9" in bodies[0]
    assert "actions/runs/8" in bodies[1]


def test_a_daily_rerun_comments_nothing_twice() -> None:
    runs = [run("Issue triage", NOW - timedelta(hours=1), conclusion="failure", run_id=9)]
    gh = FakeGitHub(runs, alarms=[alarm(5, "Issue triage")])
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: already reported in #5, 1 new run(s)"
    gh.calls.clear()
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: already reported in #5"
    assert gh.writes() == []


def test_the_issue_body_reports_the_runs_it_opened_with() -> None:
    """#2027 review F2: the next check must not re-comment runs the body already lists."""
    gh = FakeGitHub([run("Issue triage", NOW - timedelta(hours=2), conclusion="failure")])
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #42"
    gh.calls.clear()
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: already reported in #42"
    assert gh.writes() == []


def test_an_unrelated_routine_issue_is_left_alone() -> None:
    gh = FakeGitHub(
        [run("Issue triage", NOW - timedelta(hours=2), conclusion="failure")],
        alarms=[{"number": 3, "title": "Nightly missing (2026-10-21)"}],
    )
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #4"
    assert [path for _, path, _ in gh.writes()] == ["/issues"]


def test_two_red_workflows_get_one_issue_each_in_name_order() -> None:
    gh = FakeGitHub(
        [
            run(
                "Weekly proof (read-only)", NOW - timedelta(hours=2), conclusion="failure", run_id=9
            ),
            run("Issue triage", NOW - timedelta(hours=3), conclusion="failure", run_id=8),
        ]
    )
    assert check(gh, NOW) == (
        "2 red workflow(s); Issue triage: opened #42; Weekly proof (read-only): opened #43"
    )


def test_a_lost_issue_response_is_not_opened_twice() -> None:
    """#1312 F3: the issue was created and the response lost; the same-title list is the proof."""

    class Lost(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            found = super().call(method, path, body)
            if method == "POST" and path == "/issues":
                raise urllib.error.URLError("timed out")
            return found

    gh = Lost([run("Issue triage", NOW - timedelta(hours=2), conclusion="failure")])
    assert check(gh, NOW) == "1 red workflow(s); Issue triage: opened #42 (the response was lost)"
    assert [path for _, path, _ in gh.writes()] == ["/issues"]  # one attempt, one issue
    assert check(gh, NOW).startswith("1 red workflow(s); Issue triage: already reported")


def test_a_lost_issue_response_with_nothing_created_fails() -> None:
    """A lost ``POST /issues`` that opened nothing is an error, not a quiet success."""

    class Broken(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "POST":
                self.calls.append((method, path, body))
                raise urllib.error.URLError("offline")
            return super().call(method, path, body)

    with pytest.raises(RuntimeError):
        check(Broken([run("Issue triage", NOW - timedelta(hours=2), conclusion="failure")]), NOW)


# --- closing on the next green run


def test_the_alarm_closes_on_the_next_green_run() -> None:
    gh = FakeGitHub(
        [run("Issue triage", NOW - timedelta(hours=1))],
        alarms=[alarm(5, "Issue triage")],
    )
    assert check(gh, NOW) == "0 red workflow(s); Issue triage: closed #5"
    assert gh.writes() == [
        (
            "POST",
            "/issues/5/comments",
            {"body": closed_body("Issue triage", gh.served[0])},
        ),
        ("PATCH", "/issues/5", {"state": "closed", "state_reason": "completed"}),
    ]


def test_a_workflow_absent_from_the_window_keeps_its_alarm() -> None:
    """No run in the window says nothing about the workflow; only a green run closes the alarm."""
    gh = FakeGitHub([], alarms=[alarm(5, "Issue triage")])
    assert check(gh, NOW).startswith("ok: no workflow failed")
    assert gh.writes() == []


# --- paging and the transport


def test_paging_stops_once_a_page_reaches_past_the_window() -> None:
    inside = [
        run("Issue triage", NOW - timedelta(minutes=index + 1), run_id=index + 1)
        for index in range(PAGE_SIZE * 2)
    ]
    gh = FakeGitHub(inside)
    check(gh, NOW)
    assert len([call for call in gh.calls if "/actions/runs?" in call[1]]) == 3  # 2 pages + empty

    stale = [run("Issue triage", NOW - timedelta(hours=30), run_id=1), *inside[:3]]
    gh = FakeGitHub(stale)
    check(gh, NOW)
    assert len([call for call in gh.calls if "/actions/runs?" in call[1]]) == 1


def test_a_get_is_retried_and_a_write_is_sent_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1312 F3: the transport retries GETs only, so a write is never repeated by a retry."""
    attempts: list[str] = []

    def offline(*args: Any, **kwargs: Any) -> Any:
        attempts.append("attempt")
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    monkeypatch.setattr("scripts.ci_workflow_health.time.sleep", lambda seconds: None)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.URLError):
        gh.call("GET", "/issues")
    assert len(attempts) == ATTEMPTS
    attempts.clear()
    with pytest.raises(urllib.error.URLError):
        gh.call("POST", "/issues", {"title": "t"})
    assert len(attempts) == 1


# --- the workflow itself


def test_the_alarm_is_daily_main_only_and_reads_main() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    on = source.split("\non:\n", 1)[1].split("\nconcurrency:", 1)[0]
    assert 'cron: "40 4 * * *"' in on
    assert "workflow_dispatch:" in on
    assert "dry_run:" in on
    assert source.count("if: ${{ github.ref == 'refs/heads/main' }}") == 1
    assert "cancel-in-progress: false" in source
    # The script comes from main through the contents API — never from the event's ref, never git.
    assert "uses: actions/checkout" not in source
    assert "/contents/scripts/ci_workflow_health.py?ref=$REF" in source
    assert "REF: main" in source
    assert 'python3 "$SCRIPT" check' in source


def test_the_alarm_can_read_runs_and_write_issues_only() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.count("permissions: {}") == 1  # nothing at the top level
    for granted in ("actions: read", "contents: read", "issues: write"):
        assert granted in source
    for withheld in ("actions: write", "contents: write", "pull-requests: write"):
        assert withheld not in source
