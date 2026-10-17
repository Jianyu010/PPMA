"""The merger's batched queue (scripts/ci_merge.py, ADR-0021 Amendment 4, #523)."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message
from typing import Any

import pytest

from scripts import ci_merge
from scripts.ci_gate import HOLD, LABEL, GitHub
from scripts.ci_merge import (
    MAX_BATCH,
    QUEUE,
    STAGING,
    Pull,
    Staging,
    Step,
    apply,
    facts,
    plan,
    staging_facts,
)

REQUIRED = ["check", "hygiene"]


def _sha(number: int) -> str:
    return f"{number:040x}"


def _pull(number: int, *, gate: str = "success", labels: tuple[str, ...] = (), **kw: Any) -> Pull:
    return Pull(number, _sha(number), frozenset(labels), kw.pop("draft", False), gate, **kw)


def _staging(*numbers: int, run: str = "pending", current: bool = True) -> Staging:
    return Staging("5" * 40, current, tuple((n, _sha(n)) for n in numbers), run, "u")


def _actions(steps: list[Step]) -> list[tuple[str, Any]]:
    return [
        (s.action, tuple(n for n, _ in s.batch) if s.action in ("build", "land") else s.number)
        for s in steps
    ]


def _plan(pulls: list[Pull], staging: Staging | None = None, **kw: Any) -> list[tuple[str, Any]]:
    return _actions(plan(pulls, staging, can_push_workflows=kw.get("workflows", False)))


def test_green_prs_are_built_into_one_batch_oldest_first() -> None:
    assert _plan([_pull(9), _pull(5), _pull(7)]) == [("build", (5, 7, 9))]


def test_a_batch_has_at_most_max_batch_prs() -> None:
    (step,) = plan([_pull(n) for n in range(1, 10)], None, can_push_workflows=False)
    assert len(step.batch) == MAX_BATCH


def test_a_running_batch_is_left_alone() -> None:
    assert _plan([_pull(5), _pull(6), _pull(7)], _staging(5, 6)) == []


def test_a_green_batch_lands_and_the_next_one_is_built() -> None:
    steps = _plan([_pull(5), _pull(6), _pull(7)], _staging(5, 6, run="success"))
    assert steps == [("land", (5, 6)), ("build", (7,))]


def test_a_failed_batch_is_halved() -> None:
    steps = _plan([_pull(n) for n in (5, 6, 7)], _staging(5, 6, 7, run="failure"))
    assert steps == [("build", (5, 6))]


def test_a_pr_that_fails_alone_is_rejected_and_the_rest_go_on() -> None:
    steps = _plan([_pull(5), _pull(6)], _staging(5, run="failure"))
    assert steps == [("reject", 5), ("build", (6,))]


def test_a_rejected_head_stays_out() -> None:
    assert _plan([_pull(5, failed=True), _pull(6)]) == [("build", (6,))]


def test_a_missing_run_is_dispatched_again() -> None:
    steps = plan([_pull(5)], _staging(5, run="missing"), can_push_workflows=False)
    assert [s.action for s in steps] == ["dispatch"]


@pytest.mark.parametrize(
    "staging",
    [
        _staging(5, run="success", current=False),  # main moved under it
        Staging("5" * 40, True, ((5, "e" * 40),), "success"),  # the PR was pushed since
        _staging(5, 8, run="success"),  # PR 8 is no longer eligible
    ],
)
def test_a_stale_batch_is_rebuilt_never_landed(staging: Staging) -> None:
    assert _plan([_pull(5), _pull(6)], staging) == [("build", (5, 6))]


@pytest.mark.parametrize(
    "pull",
    [
        _pull(5, draft=True),
        _pull(5, labels=(HOLD,)),
        _pull(5, gate="pending"),
        _pull(5, gate="failure"),
        _pull(5, gate="missing"),
        _pull(5, person="CI-sensitive or ADR files changed (.github/x)"),
        _pull(5, landed=True),
    ],
)
def test_nothing_happens_to_a_pr_that_may_not_merge(pull: Pull) -> None:
    assert plan([pull], None, can_push_workflows=False) == []


def test_a_conflicting_pr_is_reported_never_batched() -> None:
    assert _plan([_pull(5, conflicts=True)]) == [("conflict", 5)]
    assert _plan([_pull(6, gate="pending", conflicts=True)]) == [("conflict", 6)]
    assert _plan([_pull(7, conflicts=True, draft=True)]) == []


def test_a_pr_that_needs_a_person_is_batched_with_ready() -> None:
    pull = _pull(5, labels=(LABEL,), person="CI-sensitive or ADR files changed (docs/adr/x)")
    assert _plan([pull]) == [("build", (5,))]


def test_a_workflow_change_needs_the_merge_token() -> None:
    pull = _pull(5, labels=(LABEL,), person="CI", workflows=True)
    assert _plan([pull, _pull(6)]) == [("by_hand", 5), ("build", (6,))]
    assert _plan([pull, _pull(6)], workflows=True) == [("build", (5, 6))]


def test_labels_follow_the_batch_under_test() -> None:
    steps = _plan([_pull(5, labels=(QUEUE,)), _pull(6, labels=(QUEUE, HOLD))], _staging(5))
    assert steps == [("unqueue", 6)]


class FakeGitHub(GitHub):
    """Canned PRs and a staging branch; records every write."""

    def __init__(
        self,
        pulls: list[dict[str, Any]],
        *,
        staging: dict[str, Any] | None = None,
        conflict_in_batch: tuple[int, ...] = (),
        main_moved: bool = False,
    ) -> None:
        super().__init__("o/r", "t")
        self.pulls = {int(p["number"]): p for p in pulls}
        self.staging = staging
        self.conflict_in_batch = {_sha(n) for n in conflict_in_batch}
        self.main_moved = main_moved
        self.comments: dict[int, list[str]] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def _by_sha(self, sha: str) -> dict[str, Any]:
        return next(p for p in self.pulls.values() if p["head"]["sha"] == sha)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if path == "/merges" and body["head"] in self.conflict_in_batch:
                raise urllib.error.HTTPError(path, 409, "conflict", Message(), io.BytesIO(b""))
            if path == f"/git/refs/heads/{ci_merge.BASE}" and self.main_moved:
                raise urllib.error.HTTPError(path, 422, "no ff", Message(), io.BytesIO(b"ff"))
            if path.endswith("/comments"):
                self.comments.setdefault(int(path.split("/")[2]), []).append(body["body"])
            return None
        if path.startswith("/pulls?state=open"):
            return list(self.pulls.values()) if "page=1" in path else []
        if path.startswith("/commits/") and "/check-runs" in path:
            pull = self._by_sha(path.split("/")[2])
            checks = pull.get("checks", {"check": "success", "hygiene": "success"})
            return {
                "check_runs": [
                    {"name": name, "status": "completed", "conclusion": state, "started_at": "t"}
                    if state != "in_progress"
                    else {"name": name, "status": "in_progress", "started_at": "t"}
                    for name, state in checks.items()
                ]
            }
        if path.startswith("/commits/") and "/status" in path:
            pull = self._by_sha(path.split("/")[2])
            found = [{"context": "merge-gate", "state": pull["gate"]}]
            if pull.get("queue"):
                found.append({"context": QUEUE, "state": pull["queue"]})
            return {"statuses": found}
        if path == f"/branches/{STAGING}":
            if self.staging is None:
                raise urllib.error.HTTPError(path, 404, "none", Message(), io.BytesIO(b""))
            return {"commit": {"sha": self.staging["sha"]}}
        if path.startswith("/compare/"):
            sha = path.rsplit("...", 1)[1]
            if self.staging and sha == self.staging["sha"]:
                messages = [
                    f"Merge #{n}\n\nmerge-queue: #{n} {_sha(n)}" for n in self.staging["batch"]
                ]
                return {
                    "behind_by": self.staging.get("behind_by", 0),
                    "commits": [{"commit": {"message": "a PR commit"}}]
                    + [{"commit": {"message": m}} for m in messages],
                }
            return {"ahead_by": 0 if self._by_sha(sha).get("landed") else 3}
        if path.startswith("/actions/workflows/ci.yml/runs"):
            runs = (self.staging or {}).get("runs", [])
            return {"workflow_runs": runs} if "page=1" in path else {"workflow_runs": []}
        if path == f"/git/ref/heads/{ci_merge.BASE}":
            return {"object": {"sha": "m" * 40}}
        if path.startswith("/pulls/") and path.endswith("/files?per_page=100&page=1"):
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
        "title": f"feat: change {number}",
        "draft": False,
        "labels": [{"name": n} for n in extra.pop("labels", ())],
        "head": {"sha": _sha(number), "ref": f"feat/{number}"},
        "base": {"sha": "f" * 40},
        "gate": "success",
        **extra,
    }


def test_facts_read_the_gate_the_person_rule_and_the_queue_status() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5),
            _api_pull(6, files=[".github/workflows/x.yml"]),
            _api_pull(7, gate="pending"),
            _api_pull(8, draft=True),
            _api_pull(9, queue="failure"),
            _api_pull(10, landed=True),
        ]
    )
    got = {p.number: p for p in facts(gh, REQUIRED)}
    assert (got[5].gate, got[5].person, got[5].workflows, got[5].branch) == (
        "success",
        None,
        False,
        "feat/5",
    )
    assert got[6].person is not None
    assert got[6].workflows
    assert got[7].gate == "pending"
    assert got[8].draft
    assert got[9].failed
    assert got[10].landed


def test_a_green_gate_counts_only_while_tier1_still_passes() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5, checks={"check": "success", "hygiene": "in_progress"}),
            _api_pull(6, checks={"check": "failure", "hygiene": "success"}),
            _api_pull(7),
        ]
    )
    assert {p.number: p.gate for p in facts(gh, REQUIRED)} == {
        5: "pending",
        6: "pending",
        7: "success",
    }
    reader = FakeGitHub([_api_pull(5), _api_pull(6), _api_pull(7)])
    got = {p.number: p.gate for p in facts(gh, REQUIRED, reader)}
    assert got == {5: "success", 6: "success", 7: "success"}  # check runs come from ``checks``


@pytest.mark.parametrize(
    ("runs", "state"),
    [
        ([], "missing"),
        ([{"status": "queued", "created_at": "1"}], "pending"),
        ([{"status": "completed", "conclusion": "success", "created_at": "1"}], "success"),
        ([{"status": "completed", "conclusion": "failure", "created_at": "1"}], "failure"),
        ([{"status": "completed", "conclusion": "cancelled", "created_at": "1"}], "missing"),
        (
            [
                {"status": "completed", "conclusion": "failure", "created_at": "1"},
                {"status": "completed", "conclusion": "success", "created_at": "2"},
            ],
            "success",
        ),
    ],
)
def test_staging_facts_read_the_batch_and_its_run(runs: list[dict[str, Any]], state: str) -> None:
    gh = FakeGitHub([], staging={"sha": "5" * 40, "batch": [5, 7], "runs": runs})
    assert staging_facts(gh) == Staging("5" * 40, True, ((5, _sha(5)), (7, _sha(7))), state, "")


def test_no_staging_branch_reads_as_none() -> None:
    assert staging_facts(FakeGitHub([])) is None


def test_build_resets_staging_merges_dispatches_and_labels() -> None:
    gh = FakeGitHub([_api_pull(5), _api_pull(6), _api_pull(7)], conflict_in_batch=(6,))
    pulls = facts(gh, REQUIRED)
    batch = ((5, _sha(5)), (6, _sha(6)), (7, _sha(7)))
    apply(gh, [Step("build", 0, "", "3", batch)], pulls, "run")
    assert gh.writes[0] == ("PATCH", f"/git/refs/heads/{STAGING}", {"sha": "m" * 40, "force": True})
    merges = [w for w in gh.writes if w[1] == "/merges"]
    assert [m[2]["head"] for m in merges] == [_sha(5), _sha(6), _sha(7)]
    assert merges[0][2]["commit_message"].endswith(f"merge-queue: #5 {_sha(5)}")
    assert "from feat/5" in merges[0][2]["commit_message"]
    assert ("POST", "/actions/workflows/ci.yml/dispatches", {"ref": STAGING}) in gh.writes
    labelled = [w[1] for w in gh.writes if w[1].endswith("/labels")]
    assert labelled == ["/issues/5/labels", "/issues/7/labels"]  # 6 conflicted: left out


def test_the_batch_marker_round_trips_through_staging_facts() -> None:
    message = ci_merge.BATCH_MARK.findall(f"Merge\n\nt\n\nmerge-queue: #12 {_sha(12)}")
    assert message == [("12", _sha(12))]


def test_land_fast_forwards_main_and_dispatches_the_release() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"]), _api_pull(6)])
    batch = ((5, _sha(5)), (6, _sha(6)))
    apply(gh, [Step("land", 0, "a" * 40, "green", batch)], [], "run")
    assert gh.writes[0] == ("PATCH", "/git/refs/heads/main", {"sha": "a" * 40, "force": False})
    assert ("POST", "/actions/workflows/release-contracts.yml/dispatches", {"ref": "main"}) in (
        gh.writes
    )


def test_with_the_merge_token_the_push_starts_the_release_itself() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"])])
    apply(gh, [Step("land", 0, "a" * 40, "g", ((5, _sha(5)),))], [], "run", dispatch_release=False)
    assert not [w for w in gh.writes if "dispatches" in w[1]]


def test_a_refused_fast_forward_stops_the_run() -> None:
    gh = FakeGitHub([_api_pull(5), _api_pull(6)], main_moved=True)
    steps = [
        Step("land", 0, "a" * 40, "green", ((5, _sha(5)),)),
        Step("build", 0, "", "1", ((6, _sha(6)),)),
    ]
    apply(gh, steps, [], "run")
    assert [w[1] for w in gh.writes] == ["/git/refs/heads/main"]


def test_reject_sets_the_queue_status_and_comments_once_per_head() -> None:
    gh = FakeGitHub([_api_pull(5)])
    step = Step("reject", 5, _sha(5), "failed alone: https://ci/run/1")
    apply(gh, [step], [], "run")
    apply(gh, [step], [], "run")
    status = next(w for w in gh.writes if w[1].startswith("/statuses/"))
    assert status[2]["context"] == QUEUE
    assert status[2]["state"] == "failure"
    assert status[2]["target_url"] == "https://ci/run/1"
    assert len(gh.comments[5]) == 1


def test_statuses_and_dispatches_use_the_workflow_token() -> None:
    gh, ops = FakeGitHub([_api_pull(5)]), FakeGitHub([_api_pull(5)])
    apply(
        gh,
        [Step("reject", 5, _sha(5), "failed alone: u"), Step("dispatch", 0, "s", "")],
        [],
        "run",
        ops=ops,
    )
    assert [w[1] for w in ops.writes] == [
        f"/statuses/{_sha(5)}",
        "/actions/workflows/ci.yml/dispatches",
    ]
    assert not [w for w in gh.writes if w[1].startswith(("/statuses", "/actions"))]


def test_conflict_and_by_hand_comment_once_per_head() -> None:
    gh = FakeGitHub([_api_pull(5)])
    for _ in range(2):
        apply(gh, [Step("conflict", 5, "a" * 40, ""), Step("by_hand", 5, "a" * 40, "")], [], "r")
    assert len(gh.comments[5]) == 2
    assert "conflicts with `main`" in gh.comments[5][0]
    assert "`.github/workflows/`" in gh.comments[5][1]


def test_dry_run_prints_the_steps_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub([_api_pull(5), _api_pull(6)])
    monkeypatch.setattr(ci_merge, "GitHub", lambda repo, token: gh)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert ci_merge.main(["--dry-run"]) == 0
    assert "would build #5, #6" in capsys.readouterr().out
    assert gh.writes == []
