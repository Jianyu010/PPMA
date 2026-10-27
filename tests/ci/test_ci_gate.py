"""The `ready` label and merge gate rules (scripts/ci_gate.py, ADR-0021 tiers 2 and 4)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.ci_gate import (
    AUTO_SUCCESS,
    LABEL,
    GitHub,
    finish,
    guard,
    ready_problems,
    revoke,
    tier1_problems,
)

GREEN = [
    {"name": "check", "status": "completed", "conclusion": "success", "started_at": "1"},
    {"name": "hygiene", "status": "completed", "conclusion": "success", "started_at": "1"},
]
REQUIRED = ["check", "hygiene"]


@pytest.fixture(autouse=True)
def autos(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Hand-offs to the automatic route (``auto`` is tested in test_ci_gate_auto.py)."""
    calls: list[int] = []
    monkeypatch.setattr("scripts.ci_gate.auto", lambda gh, number, *a, **k: calls.append(number))
    return calls


class FakeGitHub(GitHub):
    """Records every call; answers from canned state."""

    def __init__(self, role: str = "admin", pull: dict[str, Any] | None = None) -> None:
        super().__init__("o/r", "t")
        self.calls: list[tuple[str, str, Any]] = []
        self._role = role
        self._pull = {
            "created_at": "2026-10-15T00:00:00Z",
            **(pull or {"draft": False, "mergeable": True}),
        }
        self.runs: list[dict[str, Any]] = list(GREEN)
        self.heads: list[dict[str, Any]] = []
        self.status_history: list[dict[str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and "/statuses?" in path:
            return self.status_history
        if method == "GET" and path.startswith("/collaborators/"):
            return {"role_name": self._role}
        if method == "GET" and path.startswith("/pulls?state=closed"):
            return []
        if method == "GET" and path.startswith("/pulls/"):
            return self._pull
        if method == "GET" and "/check-runs" in path:
            return {"check_runs": self.runs}
        if method == "GET" and path.startswith("/commits/") and "/pulls" in path:
            return self.heads
        return None

    def statuses(self) -> list[tuple[str, str]]:
        return [(p, b["state"]) for m, p, b in self.calls if p.startswith("/statuses/")]

    def removed(self) -> bool:
        return any(m == "DELETE" and p.endswith(f"/labels/{LABEL}") for m, p, _ in self.calls)

    def comments(self) -> list[str]:
        return [b["body"] for m, p, b in self.calls if p.endswith("/comments")]


def _event(action: str, label: str | None = LABEL, labels: tuple[str, ...] = ()) -> dict[str, Any]:
    event: dict[str, Any] = {
        "action": action,
        "sender": {"login": "someone"},
        "pull_request": {
            "number": 7,
            "head": {"sha": "abc1234def"},
            "labels": [{"name": n} for n in labels],
        },
    }
    if label is not None:
        event["label"] = {"name": label}
    return event


def test_a_maintainer_on_a_green_pr_starts_the_scenario_gate() -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("labeled", labels=(LABEL,)), REQUIRED, "run") is True
    assert gh.statuses() == [("/statuses/abc1234def", "pending")]
    assert not gh.removed()


def test_a_writer_cannot_add_ready(autos: list[int]) -> None:
    """A refused ``ready`` hands the PR back to the automatic route (Amendment 6)."""
    gh = FakeGitHub(role="write")
    assert guard(gh, _event("labeled", labels=(LABEL,)), REQUIRED, "run") is False
    assert gh.removed()
    assert "only a maintainer" in gh.comments()[0]
    assert "no label needed" in gh.comments()[0]
    assert gh.statuses() == []
    assert autos == [7]


def test_ready_before_tier1_is_green_is_undone() -> None:
    gh = FakeGitHub()
    gh.runs = [GREEN[0], {**GREEN[1], "status": "in_progress", "conclusion": None}]
    assert guard(gh, _event("labeled", labels=(LABEL,)), REQUIRED, "run") is False
    assert gh.removed()
    assert "`hygiene` is still in_progress" in gh.comments()[0]


def test_a_conflicting_or_draft_pr_is_refused() -> None:
    problems = ready_problems("admin", {"draft": True, "mergeable": False}, GREEN, REQUIRED)
    assert any("draft" in p for p in problems)
    assert any("conflicts" in p for p in problems)


def test_ready_is_refused_while_mergeability_is_unknown(
    monkeypatch: pytest.MonkeyPatch, autos: list[int]
) -> None:
    monkeypatch.setattr("scripts.ci_gate.time.sleep", lambda _: None)
    gh = FakeGitHub(pull={"draft": False, "mergeable": None})
    assert guard(gh, _event("labeled", labels=(LABEL,)), REQUIRED, "run") is False
    assert sum(1 for m, p, _ in gh.calls if m == "GET" and p == "/pulls/7") == 6
    assert gh.removed()
    assert "has not finished checking" in gh.comments()[0]
    assert gh.statuses() == []
    assert autos == [7]


def test_a_new_pr_resets_a_green_gate_its_head_got_elsewhere() -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("opened", label=None), REQUIRED, "run") is False
    assert gh.statuses() == [("/statuses/abc1234def", "pending")]
    assert not gh.removed()
    assert gh.comments() == []


def test_an_edit_after_ready_drops_it_and_resets_the_gate() -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("edited", label=None, labels=(LABEL,)), REQUIRED, "run") is False
    assert gh.removed()
    assert "The title, body or base changed since `ready`" in gh.comments()[0]
    assert gh.statuses() == [("/statuses/abc1234def", "pending")]


def test_an_edit_without_ready_changes_nothing() -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("edited", label=None), REQUIRED, "run") is False
    assert gh.calls == []


def test_new_commits_drop_ready_and_reset_the_gate() -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("synchronize", label=None, labels=(LABEL,)), REQUIRED, "run") is False
    assert gh.removed()
    assert "New commits (head `abc1234`) since `ready`" in gh.comments()[0]
    assert gh.statuses() == [("/statuses/abc1234def", "pending")]


def test_new_commits_without_ready_only_reset_the_gate() -> None:
    gh = FakeGitHub()
    guard(gh, _event("synchronize", label=None), REQUIRED, "run")
    assert not gh.removed()
    assert gh.comments() == []


def test_other_labels_are_ignored_and_removing_ready_hands_back_to_auto(autos: list[int]) -> None:
    gh = FakeGitHub()
    assert guard(gh, _event("labeled", label="bug"), REQUIRED, "run") is False
    assert gh.calls == []
    guard(gh, _event("unlabeled"), REQUIRED, "run")
    assert gh.statuses() == []
    assert autos == [7]


def test_tier1_uses_the_latest_run_of_each_check() -> None:
    old = {**GREEN[0], "conclusion": "failure", "started_at": "0"}
    assert tier1_problems([old, *GREEN], REQUIRED) == []
    assert tier1_problems([GREEN[0]], REQUIRED) == ["`hygiene` has not run on this commit"]


def test_tier1_treats_a_queued_rerun_as_the_newest_run() -> None:
    queued = {"name": "hygiene", "status": "queued", "conclusion": None, "started_at": None}
    assert tier1_problems([queued, *GREEN], REQUIRED) == ["`hygiene` is still queued"]
    assert tier1_problems([*GREEN, queued], REQUIRED) == ["`hygiene` is still queued"]


def test_tier1_orders_runs_by_id_when_started_at_is_null() -> None:
    green = {"name": "hygiene", "status": "completed", "conclusion": "success", "started_at": "1"}
    stray = {**green, "id": 1, "started_at": None}
    failed = {**green, "id": 2, "conclusion": "failure"}
    cancelled = {**green, "id": 3, "conclusion": "cancelled", "started_at": None}
    assert tier1_problems([failed, stray, GREEN[0]], REQUIRED) == ["`hygiene` concluded failure"]
    assert tier1_problems([{**green, "id": 1}, cancelled, GREEN[0]], REQUIRED) == [
        "`hygiene` concluded cancelled"
    ]


def test_tier1_without_ids_a_run_with_no_start_time_is_the_newest() -> None:
    cancelled = {"name": "hygiene", "status": "completed", "conclusion": "cancelled"}
    assert tier1_problems([*GREEN, cancelled], REQUIRED) == ["`hygiene` concluded cancelled"]
    assert tier1_problems([cancelled, *GREEN], REQUIRED) == ["`hygiene` concluded cancelled"]


def test_tier1_a_skipped_duplicate_does_not_hide_the_run_that_ran() -> None:
    """Two ``pull_request`` runs fired a second apart on one head (draft→ready, #1219):
    the later one skipped ``hygiene`` (the higher check-run id) while the earlier one
    ran it green, and the skip must not revoke the gate."""
    green = {
        "name": "hygiene",
        "id": 119918352991,
        "status": "completed",
        "conclusion": "success",
        "started_at": "2026-10-21T15:32:12Z",
    }
    skipped = {
        "name": "hygiene",
        "id": 119918420832,
        "status": "completed",
        "conclusion": "skipped",
        "started_at": "2026-10-21T15:32:16Z",
    }
    assert tier1_problems([green, skipped], ["hygiene"]) == []
    assert tier1_problems([skipped, green], ["hygiene"]) == []


def test_tier1_a_check_that_only_ever_skipped_still_reports_skipped() -> None:
    older = {
        "name": "hygiene",
        "id": 119918352991,
        "status": "completed",
        "conclusion": "skipped",
        "started_at": "2026-10-21T15:32:12Z",
    }
    newest = {**older, "id": 119918420832, "started_at": "2026-10-21T15:32:16Z"}
    assert tier1_problems([older, newest], ["hygiene"]) == ["`hygiene` concluded skipped"]
    assert tier1_problems([newest, older], ["hygiene"]) == ["`hygiene` concluded skipped"]


def test_tier1_a_newer_failure_still_supersedes_an_older_success() -> None:
    green = {
        "name": "hygiene",
        "id": 119918352991,
        "status": "completed",
        "conclusion": "success",
        "started_at": "2026-10-21T15:32:12Z",
    }
    failed = {
        **green,
        "id": 119918420832,
        "conclusion": "failure",
        "started_at": "2026-10-21T15:32:16Z",
    }
    assert tier1_problems([green, failed], ["hygiene"]) == ["`hygiene` concluded failure"]
    assert tier1_problems([failed, green], ["hygiene"]) == ["`hygiene` concluded failure"]


def test_finish_posts_success_only_for_the_current_head_with_ready(autos: list[int]) -> None:
    pr = {"head": {"sha": "abc1234def"}, "labels": [{"name": LABEL}]}
    gh = FakeGitHub(pull=pr)
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses()[-1] == ("/statuses/abc1234def", "success")

    gh = FakeGitHub(pull={**pr, "labels": []})  # `ready` removed: the automatic route decides
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses() == []
    assert autos == [7]

    gh = FakeGitHub(pull={**pr, "head": {"sha": "newer"}})
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses() == []


def test_finish_reports_a_failed_scenario_gate() -> None:
    gh = FakeGitHub(pull={"head": {"sha": "abc1234def"}, "labels": [{"name": LABEL}]})
    finish(gh, 7, "abc1234def", "failure", "run", REQUIRED)
    assert gh.statuses() == [("/statuses/abc1234def", "failure")]


def test_finish_never_passes_a_head_another_open_pr_shares() -> None:
    pr = {"head": {"sha": "abc1234def"}, "labels": [{"name": LABEL}]}
    gh = FakeGitHub(pull=pr)
    gh.heads = [
        {"number": 7, "state": "open", "head": {"sha": "abc1234def"}},
        {"number": 9, "state": "open", "head": {"sha": "abc1234def"}},
        {"number": 5, "state": "closed", "head": {"sha": "abc1234def"}},
        {"number": 6, "state": "open", "head": {"sha": "other"}},
    ]
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses() == [("/statuses/abc1234def", "failure")]
    status = next(b for _, p, b in gh.calls if p.startswith("/statuses/"))
    assert "open PR #9;" in status["description"]

    gh.heads = gh.heads[:1] + gh.heads[2:]
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses()[-1] == ("/statuses/abc1234def", "success")


def test_finish_fails_when_a_tier1_rerun_failed_after_ready() -> None:
    gh = FakeGitHub(pull={"head": {"sha": "abc1234def"}, "labels": [{"name": LABEL}]})
    gh.runs = [*GREEN, {**GREEN[1], "conclusion": "failure", "started_at": "2"}]
    finish(gh, 7, "abc1234def", "success", "run", REQUIRED)
    assert gh.statuses() == [("/statuses/abc1234def", "failure")]
    status = next(b for _, p, b in gh.calls if p.startswith("/statuses/"))
    assert "`hygiene` concluded failure" in status["description"]


def test_a_failed_tier1_run_revokes_the_gate_and_others_do_not() -> None:
    gh = FakeGitHub()
    revoke(gh, "abc1234def", "PR hygiene", "failure", "run")
    revoke(gh, "abc1234def", "CI", "cancelled", "run")
    assert gh.statuses() == [("/statuses/abc1234def", "failure")] * 2
    gh = FakeGitHub()
    revoke(gh, "abc1234def", "CI", "success", "run")
    assert gh.calls == []


def test_a_tier1_rerun_resets_the_gate_while_it_runs() -> None:
    gh = FakeGitHub()
    revoke(gh, "abc1234def", "CI", "in_progress", "run")
    assert gh.statuses() == [("/statuses/abc1234def", "pending")]


def test_the_gate_never_reads_the_mergers_note_as_its_own_description() -> None:
    """#1670: the sweep decides what to judge from this description, so the note must not hide it.

    The combined status keeps only the latest status per context, where the merger's
    ``merger: …`` pending replaces the gate's success; the history keeps both.
    """
    gh = FakeGitHub()
    gh.status_history = [
        {
            "context": "merge-gate",
            "state": "pending",
            "description": "merger: a draft now",
            "updated_at": "2026-10-17T11:00:00Z",
        },
        {
            "context": "merge-gate",
            "state": "success",
            "description": AUTO_SUCCESS,
            "updated_at": "2026-10-17T10:00:00Z",
        },
        {
            "context": "other",
            "state": "failure",
            "description": "not the gate",
            "updated_at": "2026-10-17T12:00:00Z",
        },
    ]
    assert gh.gate_description("abc1234def") == AUTO_SUCCESS
    assert any(
        p == "/commits/abc1234def/statuses?per_page=100" for m, p, _ in gh.calls if m == "GET"
    )
    gh.status_history = gh.status_history[:1]
    assert gh.gate_description("abc1234def") == ""


def test_the_newest_status_is_the_one_the_pr_shows() -> None:
    """#1670 F4: the automatic route's "already posted" check needs the note it skips elsewhere."""
    note = {
        "context": "merge-gate",
        "state": "pending",
        "description": "merger: a draft now",
        "updated_at": "2026-10-17T11:00:00Z",
    }
    verdict = {
        "context": "merge-gate",
        "state": "success",
        "description": AUTO_SUCCESS,
        "updated_at": "2026-10-17T10:00:00Z",
    }
    gh = FakeGitHub()
    gh.status_history = [note, verdict]
    assert gh.merger_note("abc1234def")
    assert gh.gate_description("abc1234def") == AUTO_SUCCESS
    # a gate run after the note: the verdict is newest again, so nothing needs re-posting
    gh.status_history = [{**verdict, "updated_at": "2026-10-17T12:00:00Z"}, note]
    assert not gh.merger_note("abc1234def")
    gh.status_history = []
    assert not gh.merger_note("abc1234def")
