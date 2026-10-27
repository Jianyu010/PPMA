"""The sweep's request for an AI relevance re-check (scripts/ci_gate.py, #1027)."""

from __future__ import annotations

import http.client
import io
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from typing import Any, cast

import pytest

from scripts import ci_gate
from scripts.ci_gate import GitHub, request_relevance
from scripts.ci_pr_relevance import MERGE_THRESHOLD

SHA = "a" * 40
CREATED = "2026-10-15T00:00:00Z"
NOW = datetime(2026, 10, 20, tzinfo=UTC).timestamp()
PROBLEM = (
    f"{MERGE_THRESHOLD}+ PRs merged since the last relevance review;"
    " the OpenCode review re-checks it automatically"
)
PULL: dict[str, Any] = {
    "number": 23,
    "created_at": CREATED,
    "labels": [],
    "head": {"sha": SHA},
}


class Fake:
    """Comments, review runs, check runs and the writes the request makes."""

    repo = "owner/project"

    def __init__(self) -> None:
        self.comments: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self.check: dict[str, Any] = {
            "name": "check",
            "id": 1,
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-10-14T00:00:00Z",
        }
        self.posts: list[tuple[int, str]] = []
        self.reruns: list[str] = []
        self.deleted: list[str] = []
        self.rerun_fails = False

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        if path.endswith("/comments"):
            return self.comments
        return []

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        return [self.check]

    def review_runs(self, sha: str) -> list[dict[str, Any]]:
        return self.runs

    def comment(self, number: int, body: str) -> None:
        self.posts.append((number, body))

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST" and path.endswith("/comments"):
            self.posts.append((int(path.split("/")[2]), body["body"]))
            return {"id": 900 + len(self.posts)}
        if method == "DELETE":
            self.deleted.append(path)
            return None
        if path.endswith("/rerun"):
            if self.rerun_fails:
                raise urllib.error.URLError("down")
            self.reruns.append(path)
        return None


def run(number: int, **over: Any) -> dict[str, Any]:
    return {
        "id": number,
        "event": "pull_request_target",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "success",
        "run_started_at": f"2026-10-1{number}T00:00:00Z",
        "updated_at": f"2026-10-1{number}T01:00:00Z",
        **over,
    }


def request_comment(since: str = CREATED, created: str = "2026-10-19T00:00:00Z") -> dict[str, Any]:
    return {
        "user": {"login": ci_gate.REVIEW_AUTHOR},
        "created_at": created,
        "body": f"<!-- opencode-relevance:request sha={SHA} since={since} -->\nplease re-check",
    }


def test_a_new_request_posts_once_and_re_runs_the_newest_completed_review() -> None:
    gh = Fake()
    gh.runs = [run(7), run(9), run(8)]
    note = request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert note == "relevance re-check requested"
    assert len(gh.posts) == 1
    number, body = gh.posts[0]
    assert number == 23
    marker = f"<!-- opencode-relevance:request sha={SHA} since={CREATED} -->"
    assert body.splitlines()[0] == marker
    assert "Asking the OpenCode reviewer to re-check" in body
    assert gh.reruns == ["/actions/runs/9/rerun"]


@pytest.mark.parametrize(
    "check",
    [
        {"status": "in_progress", "conclusion": None},
        {"status": "queued", "conclusion": None},
        {"status": "completed", "conclusion": "failure"},
        {"status": "completed", "conclusion": "cancelled"},
    ],
)
def test_no_request_is_spent_before_the_static_check_passed(check: dict[str, Any]) -> None:
    """The preflight refuses such a run: a request now would spend an attempt on nothing."""
    gh = Fake()
    gh.runs = [run(7)]
    gh.check = {**gh.check, **check}
    note = request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert note == ""
    assert gh.posts == []
    assert gh.reruns == []


def test_an_unreadable_check_read_does_not_escape_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3: a failed read logs and returns, so the sweep keeps evaluating the other PRs."""
    gh = Fake()
    gh.runs = [run(7)]

    def check_runs(sha: str) -> list[dict[str, Any]]:
        raise urllib.error.URLError("connection reset")

    monkeypatch.setattr(gh, "check_runs", check_runs)
    note = request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert note == ""
    assert gh.posts == []
    assert gh.reruns == []


def test_a_recent_request_for_the_same_checkpoint_is_not_reposted() -> None:
    gh = Fake()
    gh.comments = [request_comment(created="2026-10-19T23:00:00Z")]
    gh.runs = [run(7, run_started_at="2026-10-19T23:30:00Z")]
    note = request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert note == "relevance re-check requested"
    assert gh.posts == []
    assert gh.reruns == []


def test_three_requests_per_head_is_the_limit() -> None:
    gh = Fake()
    gh.comments = [request_comment() for _ in range(3)]
    gh.runs = [run(7, run_started_at="2026-10-19T00:30:00Z")]
    note = request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert note.startswith(ci_gate.RELEVANCE_EXHAUSTED)
    assert gh.posts == []
    assert gh.reruns == []


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([run(7, status="in_progress", conclusion=None)], []),
        (
            [run(7, status="in_progress", conclusion=None), run(6)],
            ["/actions/runs/6/rerun"],
        ),
    ],
)
def test_an_in_progress_run_is_never_re_run(
    runs: list[dict[str, Any]], expected: list[str]
) -> None:
    gh = Fake()
    gh.runs = runs
    request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW)
    assert gh.reruns == expected


class Judge:
    """The reads ``_judge`` makes before it asks."""

    repo = "owner/project"

    def __init__(self) -> None:
        self._pull = {**PULL, "state": "open", "draft": False, "mergeable": True}

    def pull(self, number: int, wait: bool = True) -> dict[str, Any]:
        return self._pull

    def gate_description(self, sha: str) -> str:
        return ""

    def merger_note(self, sha: str) -> bool:
        return False


def _judge(monkeypatch: pytest.MonkeyPatch, problems: list[str]) -> list[list[str]]:
    asked: list[list[str]] = []
    monkeypatch.setattr(ci_gate, "auto_problems", lambda *a, **k: list(problems))
    monkeypatch.setattr(ci_gate, "request_relevance", lambda gh, pull, found: asked.append(found))
    monkeypatch.setattr(ci_gate, "_post", lambda *a, **k: False)
    ci_gate._judge(cast(GitHub, Judge()), 23, [], "run", False)
    return asked


def test_the_sweep_asks_when_every_problem_is_recheckable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _judge(monkeypatch, [PROBLEM]) == [[PROBLEM]]


def test_the_sweep_never_asks_with_a_non_recheckable_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problems = [PROBLEM, "`check` concluded failure"]
    assert _judge(monkeypatch, problems) == []


def test_an_event_driven_judgement_never_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    monkeypatch.setattr(ci_gate, "auto_problems", lambda *a, **k: [PROBLEM])
    monkeypatch.setattr(ci_gate, "request_relevance", lambda gh, pull, found: asked.append(found))
    monkeypatch.setattr(ci_gate, "_post", lambda *a, **k: False)
    ci_gate.auto(cast(GitHub, Judge()), 23, [], "run", wait=True)
    assert asked == []


def test_a_failed_re_run_deletes_its_request_so_the_next_sweep_retries() -> None:
    # F5: a request without a started review neither blocks retries nor spends the budget.
    gh = Fake()
    gh.runs = [run(7)]
    gh.rerun_fails = True
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == ""
    assert len(gh.posts) == 1
    assert gh.deleted == ["/issues/comments/901"]


def test_requests_against_an_earlier_checkpoint_do_not_spend_this_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # F6: three requests that ended in `current` moved the checkpoint; a new episode asks again.
    later = "2026-10-19T06:00:00Z"
    monkeypatch.setattr("scripts.ci_pr_relevance.checkpoint", lambda gh, pull, **_: later)
    gh = Fake()
    gh.comments = [request_comment(created="2026-10-18T00:00:00Z") for _ in range(3)]
    gh.runs = [run(7)]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == (
        "relevance re-check requested"
    )
    assert len(gh.posts) == 1
    assert "since=2026-10-19T06:00:00Z" in gh.posts[0][1]


def test_a_failed_delete_does_not_hide_the_re_run_error() -> None:
    # F14: the cleanup's own failure is printed; the request still reports nothing started.
    class DeleteFails(Fake):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "DELETE":
                raise ci_gate.BudgetSpent(path)
            return super().call(method, path, body)

    gh = DeleteFails()
    gh.runs = [run(7)]
    gh.rerun_fails = True
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == ""


def test_a_forbidden_call_is_named_with_github_s_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # #1255: "HTTP Error 403: Forbidden" alone did not say which call or which permission.
    class Forbidden(Fake):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if path.endswith("/comments") and method == "POST":
                raise urllib.error.HTTPError(
                    path,
                    403,
                    "Forbidden",
                    Message(),
                    io.BytesIO(b'{"message": "Resource not accessible"}'),
                )
            return super().call(method, path, body)

    gh = Forbidden()
    gh.runs = [run(7)]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == ""
    out = capsys.readouterr().out
    assert "failed at request comment: HTTP Error 403: Forbidden (Resource not accessible)" in out


def test_an_unreadable_error_body_still_logs_the_bare_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # #1270: a truncated body raises IncompleteRead, which is no OSError; the sweep goes on.
    class Truncated(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise http.client.IncompleteRead(b"{")

    class Forbidden(Fake):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if path.endswith("/comments") and method == "POST":
                raise urllib.error.HTTPError(path, 403, "Forbidden", Message(), Truncated())
            return super().call(method, path, body)

    gh = Forbidden()
    gh.runs = [run(7)]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == ""
    assert "failed at request comment: HTTP Error 403: Forbidden\n" in capsys.readouterr().out


def test_a_request_whose_re_run_never_started_neither_blocks_nor_counts() -> None:
    # F14: a leftover request (its cleanup failed) with no run started after it is ignored.
    gh = Fake()
    gh.comments = [request_comment(created="2026-10-19T23:00:00Z") for _ in range(3)]
    gh.runs = [run(7)]  # started 2026-10-17, before every request
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == (
        "relevance re-check requested"
    )
    assert len(gh.posts) == 1
    assert len(gh.reruns) == 1


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled"])
def test_a_run_that_could_not_review_does_not_serve_a_request(conclusion: str) -> None:
    # #1423 F2: a skipped or cancelled run started after a leftover request re-checked
    # nothing, so the request neither blocks a retry nor spends the budget.
    gh = Fake()
    gh.comments = [request_comment(created="2026-10-19T23:00:00Z") for _ in range(3)]
    gh.runs = [run(7), run(8, run_started_at="2026-10-19T23:30:00Z", conclusion=conclusion)]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == (
        "relevance re-check requested"
    )
    assert len(gh.posts) == 1
    assert len(gh.reruns) == 1


def test_an_in_progress_run_after_a_request_serves_it() -> None:
    gh = Fake()
    gh.comments = [request_comment(created="2026-10-19T23:00:00Z")]
    gh.runs = [
        run(7),
        run(8, run_started_at="2026-10-19T23:30:00Z", status="in_progress", conclusion=None),
    ]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == (
        "relevance re-check requested"
    )
    assert gh.posts == []
    assert gh.reruns == []


class Counting(Fake):
    """Counts reads of the head's review runs, by either route."""

    def __init__(self) -> None:
        super().__init__()
        self.run_reads = 0

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        if key == "workflow_runs":
            self.run_reads += 1
            return self.runs
        return super().pages(path, key, limit)

    def review_runs(self, sha: str) -> list[dict[str, Any]]:
        self.run_reads += 1
        return self.runs


@pytest.mark.parametrize("comments", [0, 1])
def test_the_head_s_review_runs_are_read_once(comments: int) -> None:
    # #1423 F3: checkpoint, the F14 filter and the re-run selection share one read.
    gh = Counting()
    gh.comments = [request_comment(created="2026-10-19T23:00:00Z")][:comments]
    gh.runs = [run(7)]
    assert request_relevance(cast(GitHub, gh), PULL, [PROBLEM], now=NOW) == (
        "relevance re-check requested"
    )
    assert gh.run_reads == 1
