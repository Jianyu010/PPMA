"""The OpenCode review preflight: no model call before the head's `check` passed (#805, #1529)."""

from __future__ import annotations

import urllib.error
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_review_guard
from scripts.ci_gate import GitHub
from scripts.ci_review_guard import Incomplete, admission_problems, dispatch_problems

SHA = "a" * 40
OLD = "b" * 40
GREEN = [
    {"name": "check", "id": 1, "status": "completed", "conclusion": "success", "started_at": "1"},
]
HYGIENE = [{**GREEN[0], "name": "hygiene"}]
OURS = 100


class FakeGitHub(GitHub):
    """Canned PR state, answered through ``call`` so the URLs the guard reads are the real ones.

    Every call must be a ``GET``: the preflight is read-only, so it can neither post a status nor
    a review that the gate would then have to trust.
    """

    def __init__(self) -> None:
        super().__init__("o/r", "t")
        self.pull_ = {
            "number": 7,
            "state": "open",
            "draft": False,
            "head": {"sha": SHA},
            "base": {"ref": "main"},
        }
        self.runs: list[dict[str, Any]] = list(GREEN)
        self.heads: list[dict[str, Any]] = [{"number": 7, "state": "open", "head": {"sha": SHA}}]
        self.review_list: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []
        self.failure: Exception | None = None

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path))
        assert method == "GET", f"{method} {path}"
        if self.failure is not None:
            raise self.failure
        if path.startswith("/pulls/"):
            return self.pull_
        if "/check-runs" in path:
            return {"check_runs": self.runs}
        if "/pulls" in path:
            return self.heads
        if path.startswith("/actions/workflows/opencode-review.yml/runs"):
            return {"workflow_runs": self.review_list}
        raise AssertionError(f"unexpected path {path}")


def _refusals(gh: FakeGitHub, **kwargs: Any) -> list[str]:
    options: dict[str, Any] = {
        "event": "pull_request_target",
        "event_sha": SHA,
        "event_base": "main",
        "run_id": OURS,
    }
    return admission_problems(gh, 7, **{**options, **kwargs})


def test_a_green_check_on_the_event_head_admits_the_review() -> None:
    gh = FakeGitHub()
    assert _refusals(gh) == []
    assert {method for method, _ in gh.calls} == {"GET"}
    assert any(path.startswith(f"/commits/{SHA}/check-runs") for _, path in gh.calls)


def test_a_head_the_event_no_longer_describes_is_refused() -> None:
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "head": {"sha": OLD}}
    assert _refusals(gh) == [f"the PR's head moved past this event (now {OLD[:7]})"]
    # The check of the newer head is not what this event's review would judge: no read of it.
    assert not any("/check-runs" in path for _, path in gh.calls)


def test_a_retargeted_base_is_refused() -> None:
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "base": {"ref": "release"}}
    assert _refusals(gh) == ["the PR's base moved from `main` to `release` since this event"]


@pytest.mark.parametrize(
    ("runs", "reason"),
    [
        (
            [{**GREEN[0], "status": "queued", "conclusion": None, "started_at": None}],
            "is still queued",
        ),
        ([{**GREEN[0], "status": "in_progress", "conclusion": None}], "is still in_progress"),
        ([{**GREEN[0], "conclusion": "failure"}], "concluded failure"),
        ([{**GREEN[0], "conclusion": "cancelled"}], "concluded cancelled"),
        ([{**GREEN[0], "conclusion": "skipped"}], "concluded skipped"),
        (HYGIENE, "has not run on this commit"),
        ([], "has not run on this commit"),
    ],
)
def test_only_a_completed_success_admits(runs: list[dict[str, Any]], reason: str) -> None:
    gh = FakeGitHub()
    gh.runs = runs
    assert _refusals(gh) == [f"`check` did not pass on this commit: `check` {reason}"]


def test_a_queued_rerun_of_the_check_is_the_newest_run() -> None:
    """A re-run after this head already passed must not be read as the older success."""
    gh = FakeGitHub()
    gh.runs = [*GREEN, {**GREEN[0], "id": 2, "status": "queued", "conclusion": None}]
    assert _refusals(gh) == ["`check` did not pass on this commit: `check` is still queued"]


def test_another_open_pr_sharing_the_head_is_refused() -> None:
    gh = FakeGitHub()
    gh.heads = [*gh.heads, {"number": 9, "state": "open", "head": {"sha": SHA}}]
    assert _refusals(gh) == ["another open PR (#9) has this head"]


def test_a_draft_or_closed_pr_is_refused() -> None:
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "draft": True}
    assert _refusals(gh) == ["the PR is a draft"]
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "state": "closed"}
    assert _refusals(gh) == ["the PR is closed"]


def test_a_newer_review_run_reviews_this_head_instead() -> None:
    gh = FakeGitHub()
    gh.review_list = [
        {"id": OURS, "conclusion": "success"},  # this run itself, or one before it
        {"id": OURS + 1, "conclusion": "success"},  # the newer one refuses or reviews
    ]
    assert _refusals(gh) == [f"a newer review run ({OURS + 1}) covers this head"]


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped"])
def test_a_newer_run_that_reviewed_nothing_does_not_stand_in_for_the_review(
    conclusion: str,
) -> None:
    """Another label's run skips at the job's ``if``: it must not silence the real review."""
    gh = FakeGitHub()
    gh.review_list = [{"id": OURS + 1, "conclusion": conclusion}]
    assert _refusals(gh) == []


def test_a_rerun_attempt_of_this_run_does_not_stand_down_for_itself() -> None:
    """A re-run keeps its run id, so the preflight of attempt 2 must admit again."""
    gh = FakeGitHub()
    gh.review_list = [{"id": OURS, "conclusion": "success", "run_attempt": 2}]
    assert _refusals(gh) == []


def test_incomplete_data_is_never_an_admission() -> None:
    gh = FakeGitHub()
    gh.pull_ = {}
    with pytest.raises(Incomplete):
        _refusals(gh)
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "head": {"sha": "not-a-sha"}}
    with pytest.raises(Incomplete):
        _refusals(gh)
    gh = FakeGitHub()
    gh.pull_ = {**gh.pull_, "base": {}}
    with pytest.raises(Incomplete):
        _refusals(gh)
    gh = FakeGitHub()
    with pytest.raises(Incomplete):
        _refusals(gh, event_sha="")


def test_a_manual_dispatch_must_come_from_the_default_branch() -> None:
    assert dispatch_problems("workflow_dispatch", "refs/heads/main", "main") == []
    assert dispatch_problems("pull_request_target", "refs/heads/any", "main") == []
    assert dispatch_problems("workflow_dispatch", "refs/heads/pr-branch", "main") == [
        "a manual dispatch must come from `main`, not `refs/heads/pr-branch`"
    ]
    assert dispatch_problems("workflow_dispatch", "", "main") == [
        "a manual dispatch must come from `main`, not `nothing`"
    ]
    with pytest.raises(Incomplete):
        dispatch_problems("workflow_dispatch", "refs/heads/main", "")


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gh: FakeGitHub, **env: str
) -> tuple[int, str]:
    """``main()``'s exit code and the ``GITHUB_OUTPUT`` lines it wrote."""
    values = {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t",
        "GITHUB_RUN_ID": str(OURS),
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "EVENT": "pull_request_target",
        "EVENT_SHA": SHA,
        "EVENT_BASE": "main",
        "REF": "refs/heads/main",
        "DEFAULT_BRANCH": "main",
        **env,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(ci_review_guard, "GitHub", lambda repo, token: gh)
    code = ci_review_guard.main(["--pr", "7"])
    output = (tmp_path / "out").read_text(encoding="utf-8") if (tmp_path / "out").exists() else ""
    return code, output


def test_main_admits_a_green_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = _run(monkeypatch, tmp_path, FakeGitHub())
    assert code == 0
    assert "admit=true" in output
    assert "::notice::" not in capsys.readouterr().out


def test_main_refuses_a_failed_check_and_still_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refusal is a decision: the run ends green with no review, and the gate stays pending."""
    gh = FakeGitHub()
    gh.runs = [{**GREEN[0], "conclusion": "failure"}]
    code, output = _run(monkeypatch, tmp_path, gh)
    assert code == 0
    assert "admit=false" in output
    assert "::notice::review preflight refused this head" in capsys.readouterr().out


def test_main_fails_closed_when_github_cannot_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub()
    gh.failure = urllib.error.URLError("connection reset")
    code, output = _run(monkeypatch, tmp_path, gh)
    assert code == 1
    assert "admit=false" in output
    assert "::error::review preflight could not decide" in capsys.readouterr().out


def test_main_refuses_a_dispatch_from_another_branch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code, output = _run(
        monkeypatch,
        tmp_path,
        FakeGitHub(),
        EVENT="workflow_dispatch",
        EVENT_SHA="",
        EVENT_BASE="",
        REF="refs/heads/ci/1529-review-preflight",
    )
    assert code == 0
    assert "admit=false" in output


def test_main_admits_a_dispatch_from_the_default_branch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code, output = _run(
        monkeypatch, tmp_path, FakeGitHub(), EVENT="workflow_dispatch", EVENT_SHA="", EVENT_BASE=""
    )
    assert code == 0
    assert "admit=true" in output
