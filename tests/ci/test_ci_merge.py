"""The merger's queue (scripts/ci_merge.py, ADR-0021 Amendment 3 point 2, #441)."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message
from typing import Any

import pytest

from scripts import ci_merge
from scripts.ci_gate import HOLD, LABEL, GitHub
from scripts.ci_merge import QUEUE, Pull, Step, apply, facts, plan

REQUIRED = ["check", "hygiene"]


def _pull(
    number: int,
    *,
    gate: str = "success",
    behind: bool = False,
    labels: tuple[str, ...] = (),
    draft: bool = False,
    conflicts: bool = False,
    person: str | None = None,
) -> Pull:
    return Pull(
        number,
        f"{number:040x}",
        frozenset(labels),
        draft,
        gate,
        behind,
        conflicts=conflicts,
        person=person,
    )


def _actions(steps: list[Step]) -> list[tuple[str, int]]:
    return [(step.action, step.number) for step in steps]


def test_green_and_up_to_date_is_merged() -> None:
    assert _actions(plan([_pull(5)], can_update=True)) == [("merge", 5)]


def test_only_the_oldest_merges_and_the_next_green_one_is_updated() -> None:
    steps = plan([_pull(9), _pull(5), _pull(7)], can_update=True)
    assert _actions(steps) == [("merge", 5), ("update", 7)]


def test_behind_is_updated_not_merged() -> None:
    assert _actions(plan([_pull(5, behind=True)], can_update=True)) == [("update", 5)]


def test_one_update_at_a_time() -> None:
    steps = plan([_pull(5, behind=True), _pull(6, behind=True)], can_update=True)
    assert _actions(steps) == [("update", 5)]


def test_the_front_of_the_queue_waits_and_nothing_else_moves() -> None:
    front = _pull(8, gate="pending", labels=(QUEUE,))
    assert plan([front, _pull(5, behind=True)], can_update=True) == []


def test_the_front_is_merged_once_green() -> None:
    front = _pull(8, labels=(QUEUE,))
    assert _actions(plan([front, _pull(9, behind=True)], can_update=True)) == [
        ("merge", 8),
        ("update", 9),
    ]


def test_a_failed_front_leaves_the_queue_and_the_next_moves() -> None:
    front = _pull(8, gate="failure", labels=(QUEUE,))
    steps = plan([front, _pull(9, behind=True)], can_update=True)
    assert _actions(steps) == [("unqueue", 8), ("update", 9)]


def test_a_green_up_to_date_pr_merges_while_the_front_is_judged() -> None:
    """Merges do not wait for the front, so a front that is never judged holds nothing back."""
    front = _pull(8, gate="pending", labels=(QUEUE,))
    assert _actions(plan([front, _pull(5), _pull(6, behind=True)], can_update=True)) == [
        ("merge", 5)
    ]


def test_a_front_behind_again_is_updated_first() -> None:
    front = _pull(8, behind=True, labels=(QUEUE,))
    steps = plan([_pull(5, behind=True), front], can_update=True)
    assert _actions(steps) == [("update", 8)]


@pytest.mark.parametrize(
    "pull",
    [
        _pull(5, draft=True),
        _pull(5, labels=(HOLD,)),
        _pull(5, gate="pending"),
        _pull(5, gate="failure"),
        _pull(5, gate="missing"),
        _pull(5, person="CI-sensitive or ADR files changed (.github/x)"),
    ],
)
def test_nothing_happens_to_a_pr_that_may_not_merge(pull: Pull) -> None:
    assert plan([pull], can_update=True) == []


def test_a_conflicting_pr_is_reported_never_merged() -> None:
    assert _actions(plan([_pull(5, conflicts=True)], can_update=True)) == [("conflict", 5)]
    pending = _pull(6, gate="pending", conflicts=True)
    assert _actions(plan([pending], can_update=True)) == [("conflict", 6)]
    assert plan([_pull(7, conflicts=True, draft=True)], can_update=True) == []


def test_a_pr_that_needs_a_person_merges_with_ready() -> None:
    pull = _pull(5, labels=(LABEL,), person="CI-sensitive or ADR files changed (.github/x)")
    assert _actions(plan([pull], can_update=True)) == [("merge", 5)]


def test_a_pr_that_needs_a_person_is_never_updated_only_told() -> None:
    pull = _pull(5, behind=True, labels=(LABEL,), person="ADR")
    assert _actions(plan([pull, _pull(6, behind=True)], can_update=True)) == [
        ("notify", 5),
        ("update", 6),
    ]


def test_without_a_merge_token_behind_prs_are_told_not_updated() -> None:
    steps = plan([_pull(5), _pull(6), _pull(7, gate="pending")], can_update=False)
    assert _actions(steps) == [("merge", 5), ("notify", 6)]


def test_a_held_front_leaves_the_queue() -> None:
    assert _actions(plan([_pull(5, labels=(QUEUE, HOLD))], can_update=True)) == [("unqueue", 5)]


class FakeGitHub(GitHub):
    """Canned open PRs; records every write."""

    def __init__(
        self,
        pulls: list[dict[str, Any]],
        *,
        refuse_merge: bool = False,
        refuse: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__("o/r", "t")
        self.pulls = {int(p["number"]): p for p in pulls}
        self.refuse_merge = refuse_merge
        self.refuse = refuse  # (method, path suffix) pairs answered with a 502
        self.comments: dict[int, list[str]] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if path.endswith("/merge") and self.refuse_merge:
                raise urllib.error.HTTPError(path, 405, "no", Message(), io.BytesIO(b"workflows"))
            if any(method == m and path.endswith(suffix) for m, suffix in self.refuse):
                raise urllib.error.HTTPError(path, 502, "bad gateway", Message(), io.BytesIO(b""))
            if path.endswith("/comments"):
                number = int(path.split("/")[2])
                self.comments.setdefault(number, []).append(body["body"])
            return None
        if path.startswith("/pulls?state=open"):
            return list(self.pulls.values()) if "page=1" in path else []
        if path.startswith("/commits/") and "/check-runs" in path:
            sha = path.split("/")[2]
            pull = next(p for p in self.pulls.values() if p["head"]["sha"] == sha)
            checks = pull.get("checks", {"check": "success", "hygiene": "success"})
            return {
                "check_runs": [
                    {"name": name, "status": "completed", "conclusion": state, "started_at": "t"}
                    if state != "in_progress"
                    else {"name": name, "status": "in_progress", "started_at": "t"}
                    for name, state in checks.items()
                ]
            }
        if path.startswith("/commits/") and path.endswith("/status"):
            sha = path.split("/")[2]
            pull = next(p for p in self.pulls.values() if p["head"]["sha"] == sha)
            return {"statuses": [{"context": "merge-gate", "state": pull["gate"]}]}
        if path.startswith("/compare/"):
            sha = path.rsplit("...", 1)[1]
            pull = next(p for p in self.pulls.values() if p["head"]["sha"] == sha)
            return {"behind_by": 2 if pull.get("behind") else 0}
        if path.startswith("/pulls/") and path.endswith(("/files?per_page=100&page=1",)):
            number = int(path.split("/")[2])
            return [{"filename": f} for f in self.pulls[number].get("files", ["src/x.py"])]
        if path.startswith("/pulls/") and "/files" in path:
            return []
        if path.startswith("/pulls/"):
            pull = self.pulls[int(path.split("/")[2])]
            return {**pull, "mergeable": not pull.get("conflicts")}
        if path.startswith("/issues/") and "/comments" in path:
            number = int(path.split("/")[2])
            return [{"body": b} for b in self.comments.get(number, [])] if "page=1" in path else []
        raise AssertionError(f"unexpected GET {path}")


def _api_pull(number: int, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "draft": False,
        "labels": [{"name": n} for n in extra.pop("labels", ())],
        "head": {"sha": f"{number:040x}"},
        "base": {"sha": "f" * 40},
        "gate": "success",
        **extra,
    }


def test_facts_read_gate_behind_and_the_person_rule() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5),
            _api_pull(6, behind=True, files=[".github/workflows/x.yml"]),
            _api_pull(7, gate="pending"),
            _api_pull(8, draft=True),
        ]
    )
    got = {p.number: p for p in facts(gh, REQUIRED)}
    assert (got[5].gate, got[5].behind, got[5].person) == ("success", False, None)
    assert got[6].behind
    assert got[6].person is not None
    assert got[7].gate == "pending"
    assert got[8].draft


def test_a_green_gate_counts_only_while_tier1_still_passes() -> None:
    """A check running again (a re-run, hygiene after an edit) holds the merge until it passes."""
    gh = FakeGitHub(
        [
            _api_pull(5, checks={"check": "success", "hygiene": "in_progress"}),
            _api_pull(6, checks={"check": "failure", "hygiene": "success"}),
            _api_pull(7),
        ]
    )
    got = {p.number: p.gate for p in facts(gh, REQUIRED)}
    assert got == {5: "pending", 6: "pending", 7: "success"}
    reader = FakeGitHub([_api_pull(5), _api_pull(6), _api_pull(7)])
    got = {p.number: p.gate for p in facts(gh, REQUIRED, reader)}
    assert got == {5: "success", 6: "success", 7: "success"}  # check runs come from ``checks``
    assert _actions(plan(facts(gh, REQUIRED), can_update=True)) == [("merge", 7)]


def test_apply_merges_pinned_to_the_head_and_dispatches_the_release() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"])])
    apply(gh, [Step("merge", 5, "a" * 40, "green")], "run")
    assert gh.writes == [
        ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": "a" * 40}),
        ("POST", "/actions/workflows/release-contracts.yml/dispatches", {"ref": "main"}),
    ]


def test_with_the_merge_token_the_push_starts_the_release_itself() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"])])
    apply(gh, [Step("merge", 5, "a" * 40, "green")], "run", dispatch_release=False)
    assert gh.writes == [("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": "a" * 40})]


def test_apply_queues_then_updates() -> None:
    gh = FakeGitHub([_api_pull(5)])
    apply(gh, [Step("update", 5, "a" * 40, "behind")], "run")
    assert gh.writes == [
        ("POST", "/issues/5/labels", {"labels": [QUEUE]}),
        ("PUT", "/pulls/5/update-branch", {"expected_head_sha": "a" * 40}),
    ]


def test_a_refused_label_moves_nothing_and_does_not_raise() -> None:
    """#521: a branch the merger updated always carries the queue marker."""
    gh = FakeGitHub([_api_pull(5)], refuse=(("POST", "/issues/5/labels"),))
    apply(gh, [Step("update", 5, "a" * 40, "behind")], "run")
    assert gh.writes == [("POST", "/issues/5/labels", {"labels": [QUEUE]})]


def test_a_refused_update_is_commented_and_unqueued() -> None:
    gh = FakeGitHub([_api_pull(5)], refuse=(("PUT", "/pulls/5/update-branch"),))
    apply(gh, [Step("update", 5, "a" * 40, "behind")], "run")
    assert ("DELETE", f"/issues/5/labels/{QUEUE}", None) in gh.writes
    assert len(gh.comments[5]) == 1
    assert "could not update" in gh.comments[5][0]


def test_a_refused_unqueue_after_a_refused_update_does_not_raise() -> None:
    gh = FakeGitHub(
        [_api_pull(5)],
        refuse=(("PUT", "/pulls/5/update-branch"), ("DELETE", f"/labels/{QUEUE}")),
    )
    apply(gh, [Step("update", 5, "a" * 40, "behind")], "run")
    assert len(gh.comments[5]) == 1


def test_a_refused_merge_is_commented_once_per_head_not_raised() -> None:
    gh = FakeGitHub([_api_pull(5)], refuse_merge=True)
    apply(gh, [Step("merge", 5, "a" * 40, "green")], "run")
    apply(gh, [Step("merge", 5, "a" * 40, "green")], "run")
    assert len(gh.comments[5]) == 1
    assert "could not merge" in gh.comments[5][0]
    assert "workflows" in gh.comments[5][0]


def test_facts_see_a_conflict_on_a_pending_pr_and_it_is_commented_once() -> None:
    gh = FakeGitHub([_api_pull(5, gate="pending", conflicts=True)])
    (pull,) = facts(gh, REQUIRED)
    assert pull.conflicts
    steps = plan([pull], can_update=True)
    apply(gh, steps, "run")
    apply(gh, steps, "run")
    assert len(gh.comments[5]) == 1
    assert "conflicts with `main`" in gh.comments[5][0]


def test_notify_comments_once_per_head() -> None:
    gh = FakeGitHub([_api_pull(5)])
    apply(gh, [Step("notify", 5, "a" * 40, "behind")], "run")
    apply(gh, [Step("notify", 5, "a" * 40, "behind")], "run")
    assert len(gh.comments[5]) == 1
    apply(gh, [Step("notify", 5, "b" * 40, "behind")], "run")
    assert len(gh.comments[5]) == 2


def test_dry_run_prints_the_steps_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub([_api_pull(5), _api_pull(6, behind=True)])
    monkeypatch.setattr(ci_merge, "GitHub", lambda repo, token: gh)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("MERGE_CAN_UPDATE", "true")
    assert ci_merge.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would merge #5" in out
    assert "would update #6" in out
    assert gh.writes == []


def test_a_release_pr_is_never_behind_so_it_merges_with_ready() -> None:
    """A stable release PR merges while main moves on (ADR-0021 Amendment 4, #527)."""
    release = {"sha": "a" * 40, "ref": "release-pr/ppma-v0.1.0"}
    files = ["CHANGELOG.md", "pyproject.toml"]
    gh = FakeGitHub(
        [
            {**_api_pull(5, behind=True, files=files, labels=(LABEL,)), "head": release},
            _api_pull(6, behind=True, files=files),  # not on a release branch
            {
                **_api_pull(7, behind=True, files=[*files, "src/x.py"]),
                "head": {"sha": "b" * 40, "ref": "release-pr/ppma-v0.2.0"},
            },
        ]
    )
    got = {p.number: p for p in facts(gh, REQUIRED)}
    assert not got[5].behind
    assert got[5].person is not None  # pyproject.toml: only a person's ready passes it
    assert got[6].behind
    assert got[7].behind  # more than the version and the CHANGELOG
    assert ("merge", 5) in _actions(plan(list(got.values()), can_update=True))


def test_a_merged_release_pr_dispatches_the_ppma_release() -> None:
    gh = FakeGitHub([_api_pull(5, files=["CHANGELOG.md", "pyproject.toml"])])
    apply(gh, [Step("merge", 5, "a" * 40, "green")], "run")
    assert gh.writes == [
        ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": "a" * 40}),
        ("POST", "/actions/workflows/release-ppma.yml/dispatches", {"ref": "main"}),
    ]
