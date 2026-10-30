"""The merger (scripts/ci_merge.py, ADR-0021 Amendment 5, #523)."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import zlib
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_merge
from scripts.ci_gate import (
    HOLD,
    OVERRIDE,
    REVIEW_CLEAN,
    THROTTLED_LABELS,
    GitHub,
)
from scripts.ci_merge import QUEUE, Pull, Step, Throttle, apply, facts, plan, throttle

REQUIRED = ["check", "hygiene"]


def _pull(
    number: int,
    *,
    gate: str = "success",
    labels: tuple[str, ...] = (),
    draft: bool = False,
    conflicts: bool = False,
) -> Pull:
    return Pull(
        number,
        f"{number:040x}",
        frozenset(labels),
        draft,
        gate,
        conflicts=conflicts,
    )


def _sha(number: int) -> str:
    return f"{number:040x}"


def _actions(steps: list[Step]) -> list[tuple[str, int]]:
    return [(step.action, step.number) for step in steps]


def test_every_green_pr_merges_oldest_first() -> None:
    """No up-to-date rule: main moving does not make a green gate stale (Amendment 5)."""
    steps = plan([_pull(9), _pull(5), _pull(7), _pull(6, gate="pending")])
    assert _actions(steps) == [("merge", 5), ("merge", 7), ("merge", 9)]


@pytest.mark.parametrize(
    "pull",
    [
        _pull(5, draft=True),
        _pull(5, labels=(HOLD,)),
        _pull(5, gate="pending"),
        _pull(5, gate="failure"),
        _pull(5, gate="missing"),
    ],
)
def test_nothing_happens_to_a_pr_that_may_not_merge(pull: Pull) -> None:
    assert plan([pull]) == []


def test_a_conflicting_pr_is_reported_never_merged() -> None:
    assert _actions(plan([_pull(5, conflicts=True)])) == [("conflict", 5)]
    assert _actions(plan([_pull(6, gate="pending", conflicts=True)])) == [("conflict", 6)]
    assert plan([_pull(7, conflicts=True, draft=True)]) == []


def test_the_old_queue_label_is_removed() -> None:
    steps = plan([_pull(5, labels=(QUEUE,)), _pull(6, gate="pending", labels=(QUEUE,))])
    assert _actions(steps) == [("unqueue", 5), ("unqueue", 6), ("merge", 5)]


class FakeGitHub(GitHub):
    """Canned open PRs; records every write."""

    def __init__(
        self,
        pulls: list[dict[str, Any]],
        *,
        refuse_merge: bytes = b"",
        state: dict[str, Any] | None = None,
        events: dict[int, list[dict[str, Any]]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.pulls = {int(p["number"]): p for p in pulls}
        self.refuse_merge = refuse_merge  # the 405's body for every merge, when set
        self.refuse_status = False  # a 403 from every status write, when set
        self.state = state  # the open `nightly/red` issue (#2067), when one is seeded
        self.events = events or {}
        self.comments: dict[int, list[str]] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if path.startswith("/statuses/") and self.refuse_status:
                raise urllib.error.HTTPError(path, 403, "forbidden", Message(), io.BytesIO(b""))
            if path.endswith("/merge") and self.refuse_merge:
                body_ = io.BytesIO(self.refuse_merge)
                raise urllib.error.HTTPError(path, 405, "no", Message(), body_)
            if path.endswith("/comments"):
                number = int(path.split("/")[2])
                self.comments.setdefault(number, []).append(body["body"])
            return None
        if path.startswith("/issues?state=open"):
            # #2067: the merger reads the one open `nightly/red` state issue, if any.
            return [self.state] if self.state and "page=1" in path else []
        if path.startswith("/issues/") and "/events" in path:
            number = int(path.split("/")[2])
            return self.events.get(number, []) if "page=1" in path else []
        if path.startswith("/pulls?state=open"):
            return list(self.pulls.values()) if "page=1" in path else []
        if path.startswith("/pulls?state=closed"):
            return []  # no newly merged PRs in these otherwise unrelated merge fixtures
        if path.startswith("/actions/workflows/"):
            return {"workflow_runs": []}  # no AI relevance verdict in these merge fixtures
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
        if path.startswith("/commits/") and "/statuses?" in path:
            sha = path.split("/")[2]
            pull = next(p for p in self.pulls.values() if p["head"]["sha"] == sha)
            # The history endpoint answers with a bare list, unlike the combined status.
            return pull.get("statuses", [{"context": "merge-gate", "state": pull["gate"]}])
        if path.startswith("/pulls/") and path.endswith(("/files?per_page=100&page=1",)):
            number = int(path.split("/")[2])
            return [{"filename": f} for f in self.pulls[number].get("files", ["src/x.py"])]
        if path.startswith("/pulls/") and "/files" in path:
            return []
        if path.startswith("/pulls/") and "/reviews" in path:
            return []
        if path.startswith("/pulls/"):
            pull = self.pulls[int(path.split("/")[2])]
            return {**pull, "mergeable": not pull.get("conflicts")}
        if path.startswith("/issues/") and "/comments" in path:
            number = int(path.split("/")[2])
            return [{"body": b} for b in self.comments.get(number, [])] if "page=1" in path else []
        raise AssertionError(f"unexpected GET {path}")


def _green(updated_at: str = "2026-10-17T10:00:00Z") -> dict[str, Any]:
    """The gate's own green verdict on a head."""
    return {
        "context": "merge-gate",
        "state": "success",
        "description": "reviewed, tier 1 and scenario gate passed",
        "updated_at": updated_at,
    }


def _api_pull(number: int, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "created_at": "2026-10-15T00:00:00Z",
        "draft": False,
        "labels": [{"name": n} for n in extra.pop("labels", ())],
        "head": {"sha": f"{number:040x}"},
        "base": {"sha": "f" * 40},
        "gate": "success",
        **extra,
    }


def test_facts_read_the_gate_whatever_the_pr_changes() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5),
            _api_pull(6, files=[".github/workflows/x.yml"]),
            _api_pull(7, gate="pending"),
            _api_pull(8, draft=True),
        ]
    )
    got = {p.number: p for p in facts(gh, REQUIRED)}
    assert got[5].gate == "success"
    assert got[6].blocked() is None  # a CI change needs no person (Amendment 6)
    assert got[7].gate == "pending"
    assert got[8].draft
    assert gh.writes == []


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
    # #1670: the two green heads that are held still say why, instead of keeping a green status.
    assert _actions(plan(facts(gh, REQUIRED))) == [
        ("pending", 5),
        ("pending", 6),
        ("merge", 7),
    ]


def test_apply_merges_pinned_to_the_head_and_dispatches_the_release() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"])])
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run")
    assert gh.writes == [
        ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": _sha(5)}),
        ("POST", "/actions/workflows/release-contracts.yml/dispatches", {"ref": "main"}),
    ]


def test_with_the_merge_token_the_push_starts_the_release_itself() -> None:
    gh = FakeGitHub([_api_pull(5, files=["contracts/pyproject.toml"])])
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run", dispatch_release=False)
    assert gh.writes == [("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": _sha(5)})]


def test_a_refused_merge_is_commented_once_per_head_not_raised() -> None:
    gh = FakeGitHub([_api_pull(5)], refuse_merge=b"workflows")
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run")
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run")
    assert len(gh.comments[5]) == 1
    assert "could not merge" in gh.comments[5][0]
    assert "workflows" in gh.comments[5][0]


def test_a_refusal_only_the_merger_knows_flips_the_gate_to_pending() -> None:
    """#1670: a green head the merger will not take must say why, not stay green."""
    gh = FakeGitHub([_api_pull(5, statuses=[_green()])])
    pull = Pull(5, _sha(5), frozenset(), False, "pending", refusal="linked Issue #17 changed")
    steps = plan([pull])
    assert _actions(steps) == [("pending", 5)]
    apply(gh, steps, "run")
    assert gh.writes == [
        (
            "POST",
            f"/statuses/{_sha(5)}",
            {
                "state": "pending",
                "context": "merge-gate",
                "description": "merger: linked Issue #17 changed",
                "target_url": "run",
            },
        )
    ]


def test_one_refusal_posts_one_status_per_reason() -> None:
    """The 15-minute sweep must not append a status per run."""
    statuses = [
        _green(),
        {
            "context": "merge-gate",
            "state": "pending",
            "description": "merger: a draft now",
            "updated_at": "2026-10-17T11:00:00Z",
        },
    ]
    gh = FakeGitHub([_api_pull(5, statuses=statuses)])
    apply(gh, [Step("pending", 5, _sha(5), "a draft now")], "run")
    apply(gh, [Step("pending", 5, _sha(5), "a draft now")], "run")
    assert gh.writes == []
    apply(gh, [Step("pending", 5, _sha(5), "a new reason")], "run")
    assert [body["description"] for _, _, body in gh.writes] == ["merger: a new reason"]


def test_the_merge_job_may_write_the_merger_note() -> None:
    """#1670 F1: the note is a commit status, so the merge job needs ``statuses: write``."""
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/gate-queue.yml").read_text(encoding="utf-8")
    permissions = workflow.split("\n  merge:\n", 1)[1].split("\n    steps:", 1)[0]
    assert "statuses: write" in permissions
    assert "statuses: read" not in permissions


def test_a_gate_that_is_no_longer_green_is_never_overlaid() -> None:
    """#1670 F2: a newer failure or pending keeps its verdict and reason."""
    for state in ("failure", "pending", "error"):
        statuses = [
            _green(),
            {
                "context": "merge-gate",
                "state": state,
                "description": "a revoke landed",
                "updated_at": "2026-10-17T11:00:00Z",
            },
        ]
        gh = FakeGitHub([_api_pull(5, statuses=statuses)])
        ci_merge._post_pending(gh, _sha(5), "`merge-gate` is failure now", "run")
        assert gh.writes == [], state


@pytest.mark.parametrize(
    "extra",
    [
        {"state": "closed"},
        {"base": {"ref": "next"}},
        {"head": {"sha": "0" * 40}},
        {"gate": "failure"},
    ],
)
def test_a_refusal_is_noted_only_on_the_head_it_was_judged_on(extra: dict[str, Any]) -> None:
    """#1670 F5: ``plan`` reads a snapshot; the write re-reads before it puts the note down."""
    gh = FakeGitHub([_api_pull(5, **extra)])
    apply(gh, [Step("pending", 5, _sha(5), "a finding arrived")], "run")
    assert gh.writes == []


def test_a_status_write_that_fails_does_not_stop_the_run() -> None:
    """#1670 F3: the note is informational; a 403 must not skip every PR after this one."""
    gh = FakeGitHub([_api_pull(5), _api_pull(7)])
    gh.refuse_status = True
    steps = [
        Step("pending", 5, _sha(5), "a finding arrived"),
        Step("merge", 7, _sha(7), "`merge-gate` green"),
    ]
    apply(gh, steps, "run")
    assert ("PUT", "/pulls/7/merge", {"merge_method": "merge", "sha": _sha(7)}) in gh.writes


def test_the_merger_reads_its_own_pending_as_the_gates_verdict() -> None:
    """Otherwise its own write deadlocks a PR only the merger can unblock."""
    statuses = [
        {
            "context": "merge-gate",
            "state": "success",
            "description": "reviewed, tier 1 and scenario gate passed",
            "updated_at": "2026-10-17T10:00:00Z",
        },
        {
            "context": "merge-gate",
            "state": "pending",
            "description": "merger: a draft now",
            "updated_at": "2026-10-17T11:00:00Z",
        },
    ]
    gh = FakeGitHub([_api_pull(5, statuses=statuses)])
    assert ci_merge.gate_state(gh, _sha(5)) == "success"
    only_merger = [statuses[1]]
    assert ci_merge.gate_state(FakeGitHub([_api_pull(6, statuses=only_merger)]), _sha(6)) == (
        "pending"
    )


def test_the_merger_reads_the_status_history_not_the_combined_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1670: the combined status keeps only the latest per context — the note itself."""
    gh = FakeGitHub([_api_pull(5)])
    paths: list[str] = []
    call = gh.call

    def recording(method: str, path: str, body: Any = None) -> Any:
        if method == "GET":
            paths.append(path)
        return call(method, path, body)

    monkeypatch.setattr(gh, "call", recording)
    ci_merge.gate_state(gh, _sha(5))
    assert f"/commits/{_sha(5)}/statuses?per_page=100" in paths


def test_facts_says_why_it_downgraded_a_green_gate_but_writes_nothing() -> None:
    gh = FakeGitHub([_api_pull(5, checks={"check": "in_progress", "hygiene": "success"})])
    (pull,) = facts(gh, REQUIRED)
    assert pull.gate == "pending"
    assert pull.refusal.startswith("tier 1:")
    assert gh.writes == []
    already = FakeGitHub([_api_pull(6, gate="pending")])
    assert facts(already, REQUIRED)[0].refusal == ""
    assert already.writes == []


def test_a_pr_an_earlier_merge_put_in_conflict_is_skipped_quietly() -> None:
    """The next run reads the conflict and says so; one run never stops at a refused merge."""
    gh = FakeGitHub([_api_pull(5), _api_pull(6)], refuse_merge=b"Pull Request is not mergeable")
    apply(gh, [Step("merge", 5, _sha(5), "green"), Step("merge", 6, _sha(6), "green")], "run")
    assert [w[1] for w in gh.writes] == ["/pulls/5/merge", "/pulls/6/merge"]
    assert gh.comments == {}


def test_facts_see_a_conflict_on_a_pending_pr_and_it_is_commented_once() -> None:
    gh = FakeGitHub([_api_pull(5, gate="pending", conflicts=True)])
    (pull,) = facts(gh, REQUIRED)
    assert pull.conflicts
    steps = plan([pull])
    apply(gh, steps, "run")
    apply(gh, steps, "run")
    assert len(gh.comments[5]) == 1
    assert "conflicts with `main`" in gh.comments[5][0]


def test_dry_run_prints_the_steps_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub([_api_pull(5), _api_pull(6)])
    monkeypatch.setattr(ci_merge, "GitHub", lambda repo, token: gh)
    monkeypatch.setattr(ci_merge, "hold_label_exists", lambda _gh: True)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert ci_merge.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would merge #5" in out
    assert "would merge #6" in out
    assert gh.writes == []


def test_a_missing_hold_label_stops_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub([_api_pull(5)])
    monkeypatch.setattr(ci_merge, "GitHub", lambda repo, token: gh)
    monkeypatch.setattr(ci_merge, "hold_label_exists", lambda _gh: False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert ci_merge.main([]) == 1
    assert "no `pr/hold` (or legacy) label" in capsys.readouterr().out
    assert gh.writes == []


def test_the_newest_gate_status_wins() -> None:
    """F1 of #524's review: a stale success never outranks a later pending."""
    statuses = [
        {"context": "merge-gate", "state": "success", "updated_at": "2026-10-17T10:00:00Z"},
        {"context": "merge-gate", "state": "pending", "updated_at": "2026-10-17T11:00:00Z"},
    ]
    gh = FakeGitHub([_api_pull(5, statuses=statuses)])
    assert ci_merge.gate_state(gh, _sha(5)) == "pending"
    assert ci_merge.gate_state(FakeGitHub([_api_pull(6, statuses=[])]), _sha(6)) == "missing"


@pytest.mark.parametrize(
    ("pull", "why", "noted"),
    [
        (_api_pull(5, labels=(HOLD,)), "`pr/hold` added", True),
        (_api_pull(5, draft=True), "a draft now", True),
        (_api_pull(5, gate="pending"), "`merge-gate` is pending now", False),
        (_api_pull(5, state="closed"), "no longer open", False),
        (
            _api_pull(5, base={"sha": "f" * 40, "ref": "release"}),
            "its base is no longer `main`",
            False,
        ),
    ],
)
def test_each_merge_rereads_its_pr_first(pull: dict[str, Any], why: str, noted: bool) -> None:
    """F4: one run merges several PRs, so a hold added meanwhile still stops a later one."""
    gh = FakeGitHub([pull])
    assert ci_merge.still_mergeable(gh, 5, _sha(5)) == why
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run")
    assert [path for method, path, _ in gh.writes if method == "PUT"] == []
    if not noted:
        assert gh.writes == []  # #1670: no note where the gate no longer applies or is red
    else:
        # #1670: the head still reads green, so the refusal is written where people look.
        assert [path for method, path, _ in gh.writes] == [f"/statuses/{_sha(5)}"]


def test_a_pr_pushed_since_the_plan_is_not_merged() -> None:
    gh = FakeGitHub([_api_pull(5)])
    assert ci_merge.still_mergeable(gh, 5, "e" * 40) == "pushed since"


def test_the_release_is_dispatched_once_per_run() -> None:
    """F5: two contracts PRs merged in one run start one release."""
    files = ["contracts/pyproject.toml"]
    gh = FakeGitHub([_api_pull(5, files=files), _api_pull(6, files=files)])
    apply(gh, [Step("merge", 5, _sha(5), "g"), Step("merge", 6, _sha(6), "g")], "run")
    assert [w[1] for w in gh.writes] == [
        "/pulls/5/merge",
        "/pulls/6/merge",
        "/actions/workflows/release-contracts.yml/dispatches",
    ]


def test_a_tier1_run_failing_since_the_plan_stops_the_merge() -> None:
    """F7: the re-check reads the tier-1 runs, as facts does (#500)."""
    gh = FakeGitHub([_api_pull(5, checks={"check": "failure", "hygiene": "success"})])
    apply(gh, [Step("merge", 5, _sha(5), "green")], "run", required=REQUIRED)
    assert [path for method, path, _ in gh.writes if method == "PUT"] == []
    assert [body["state"] for _, path, body in gh.writes if path.startswith("/statuses/")] == [
        "pending"
    ]
    assert ci_merge.still_mergeable(gh, 5, _sha(5), required=REQUIRED) == (
        "`check` concluded failure"
    )


def test_merger_rechecks_a_late_unanswered_review_even_on_a_green_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new suggestion after gate success must not race the merger (#670)."""
    sha = _sha(5)
    state = {"findings": [{"id": "F1", "status": "open"}]}
    marker = base64.b64encode(zlib.compress(json.dumps(state).encode())).decode()
    review = {
        "user": {"login": "github-actions[bot]"},
        "body": (
            f"### OpenCode review\n\n{REVIEW_CLEAN}"
            f"\n<!-- opencode-review:sha={sha} -->"
            f"\n<!-- opencode-review:state={marker} -->"
        ),
        "submitted_at": "2026-10-17T08:05:00Z",
    }
    gh = FakeGitHub([_api_pull(5, user={"login": "dev"})])
    monkeypatch.setattr(gh, "reviews", lambda _number: [review])
    monkeypatch.setattr(
        gh,
        "review_runs",
        lambda _sha: [
            {
                "event": "pull_request_target",
                "head_sha": sha,
                "conclusion": "success",
                "run_started_at": "2026-10-17T08:00:00Z",
                "updated_at": "2026-10-17T08:10:00Z",
            }
        ],
    )
    monkeypatch.setattr(gh, "base_changed_at", lambda _number: "")
    monkeypatch.setattr(gh, "threads", lambda _number: [])
    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(gh, "issue_comments", lambda _number, _since: replies)

    steps = [Step("merge", 5, sha, "green")]
    apply(gh, steps, "run", required=REQUIRED, dispatch_release=False)
    assert [path for method, path, _ in gh.writes if method == "PUT"] == []
    # #1670: the refusal is visible as the merger's own pending status.
    assert gh.writes[0][0] == "POST"
    assert gh.writes[0][1] == f"/statuses/{sha}"
    replies.append(
        {
            "user": {"login": "dev"},
            "body": "F1: Reviewed and not applicable to this API.",
            "created_at": "2026-10-17T08:06:00Z",
        }
    )
    apply(gh, steps, "run", required=REQUIRED, dispatch_release=False)
    assert gh.writes[-1] == ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": sha})


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("temporary connection reset"),
        urllib.error.HTTPError("url", 503, "unavailable", Message(), None),
        RuntimeError("incomplete review threads"),
    ],
)
def test_merge_recheck_failure_skips_only_affected_pr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    """#670 F7: a failed review API read must not merge that PR or abort later merges."""
    gh = FakeGitHub([_api_pull(5), _api_pull(6)])
    original = ci_merge.still_mergeable

    def recheck(
        client: GitHub,
        number: int,
        sha: str,
        *,
        required: list[str] | None = None,
        checks: GitHub | None = None,
    ) -> str | None:
        if number == 5:
            # Simulates an HTTP, GraphQL, or malformed-response failure during
            # the extra review/findings read in still_mergeable().
            raise error
        return original(client, number, sha, required=None, checks=checks)

    monkeypatch.setattr(ci_merge, "still_mergeable", recheck)
    steps = [Step("merge", n, _sha(n), "green") for n in (5, 6)]
    with pytest.raises(RuntimeError, match=r"eligibility re-check failed for #5"):
        apply(gh, steps, "run", required=REQUIRED, dispatch_release=False)
    assert [path for method, path, _ in gh.writes if method == "PUT"] == ["/pulls/6/merge"]
    assert "merge: #5 skipped (eligibility re-check failed:" in capsys.readouterr().out


def test_merge_recheck_does_not_treat_unknown_exceptions_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The conservative boundary must never call PUT when the read failed."""
    gh = FakeGitHub([_api_pull(5)])

    def broke(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("API response shape changed")

    monkeypatch.setattr(ci_merge, "still_mergeable", broke)
    with pytest.raises(RuntimeError, match=r"eligibility re-check failed for #5"):
        apply(gh, [Step("merge", 5, _sha(5), "green")], "run", required=REQUIRED)
    assert gh.writes == []


def test_global_auth_failure_never_looks_like_a_green_merge_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#670 F8: isolate each candidate, but fail the overall job after the sweep."""
    gh = FakeGitHub([_api_pull(5), _api_pull(6)])

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise urllib.error.HTTPError("url", 403, "bad credentials", Message(), None)

    monkeypatch.setattr(ci_merge, "still_mergeable", forbidden)
    with pytest.raises(RuntimeError, match=r"eligibility re-check failed for #5, #6"):
        apply(
            gh,
            [Step("merge", n, _sha(n), "green") for n in (5, 6)],
            "run",
            required=REQUIRED,
        )
    assert gh.writes == []


def test_a_merged_release_pr_dispatches_the_ppma_release() -> None:
    """A stable release PR changes the CHANGELOG (ADR-0021 Amendment 4, #527)."""
    gh = FakeGitHub(
        [
            _api_pull(5, files=["CHANGELOG.md", "pyproject.toml"]),
            _api_pull(6, files=["contracts/pyproject.toml"]),
        ]
    )
    apply(gh, [Step("merge", 5, _sha(5), "green"), Step("merge", 6, _sha(6), "green")], "run")
    assert gh.writes[-2:] == [
        ("POST", "/actions/workflows/release-contracts.yml/dispatches", {"ref": "main"}),
        ("POST", "/actions/workflows/release-ppma.yml/dispatches", {"ref": "main"}),
    ]


def _label_gh(status: int | None, *, legacy_only: bool = False) -> GitHub:
    class Gh(GitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            assert method == "GET"
            code = 404 if legacy_only and path == "/labels/pr%2Fhold" else status
            if code is not None:
                raise urllib.error.HTTPError(path, code, "x", Message(), io.BytesIO(b""))
            return {"name": path}

    return Gh("o/r", "t")


def test_the_hold_label_check_reads_the_label_the_merger_stops_on() -> None:
    assert ci_merge.hold_label_exists(_label_gh(None)) is True
    assert ci_merge.hold_label_exists(_label_gh(404)) is False
    assert ci_merge.hold_label_exists(_label_gh(None, legacy_only=True)) is True
    with pytest.raises(urllib.error.HTTPError):
        ci_merge.hold_label_exists(_label_gh(500))


def test_the_labeling_manifest_lists_the_hold_label() -> None:
    manifest = Path(__file__).resolve().parents[2].joinpath("LABELING.md").read_text()
    assert f"| {HOLD} |" in manifest


# #2067: the nightly red-streak throttle. The state is one open `nightly/red` issue whose title
# and marker carry the streak; the throttle holds feature work and lets fixes through.
def _state(streak: int, hard: bool = False, *, body: str | None = None) -> dict[str, Any]:
    marker = f"<!-- ppma-nightly-state: run=7 streak={streak} hard={1 if hard else 0} -->"
    return {
        "number": 99,
        "title": f"Nightly red streak ({streak})",
        "body": marker if body is None else body,
    }


def test_one_red_night_does_not_stop_features() -> None:
    gh = FakeGitHub([_api_pull(5, labels=["type/feature"])], state=_state(1))
    assert _actions(plan(facts(gh, REQUIRED))) == [("merge", 5)]


def test_two_red_nights_hold_features_but_let_a_fix_through() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5, labels=["type/feature"]),
            _api_pull(6, labels=["type/bug"]),
        ],
        state=_state(2),
    )
    steps = plan(facts(gh, REQUIRED))
    assert _actions(steps) == [("throttled", 5), ("merge", 6)]
    assert "streak 2" in steps[0].reason


def test_a_hard_red_night_throttles_at_once() -> None:
    gh = FakeGitHub([_api_pull(5, labels=["new feature"])], state=_state(1, hard=True))
    steps = plan(facts(gh, REQUIRED))
    assert _actions(steps) == [("throttled", 5)]
    assert "soak/live" in steps[0].reason


@pytest.mark.parametrize("label", sorted(THROTTLED_LABELS))
def test_every_throttled_label_is_held(label: str) -> None:
    gh = FakeGitHub([_api_pull(5, labels=[label])], state=_state(2))
    assert _actions(plan(facts(gh, REQUIRED))) == [("throttled", 5)]


@pytest.mark.parametrize(
    "label", ["type/bug", "type/docs", "type/test", "type/ci", "priority/critical"]
)
def test_fixes_still_merge_through_a_red_streak(label: str) -> None:
    gh = FakeGitHub([_api_pull(5, labels=[label])], state=_state(2))
    assert _actions(plan(facts(gh, REQUIRED))) == [("merge", 5)]


def test_a_malformed_state_fails_closed_only_for_the_throttle() -> None:
    gh = FakeGitHub(
        [
            _api_pull(5, labels=["type/feature"]),
            _api_pull(6, labels=["type/bug"]),
        ],
        state={"number": 99, "title": "Nightly red streak (?)", "body": "edited by hand"},
    )
    assert _actions(plan(facts(gh, REQUIRED))) == [("throttled", 5), ("merge", 6)]


def test_a_state_read_error_merges_and_warns(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if path.startswith("/issues?state=open"):
                raise urllib.error.HTTPError(path, 502, "bad gateway", Message(), io.BytesIO(b""))
            return super().call(method, path, body)

    gh = Broken([_api_pull(5, labels=["type/feature"])])
    assert _actions(plan(facts(gh, REQUIRED))) == [("merge", 5)]
    assert "::warning::" in capsys.readouterr().out


def _owner_event() -> dict[str, Any]:
    return {"event": "labeled", "label": {"name": OVERRIDE}, "actor": {"login": "o"}}


def test_the_owner_override_releases_one_feature_merge() -> None:
    gh = FakeGitHub(
        [_api_pull(5, labels=["type/feature", OVERRIDE])],
        state=_state(2),
        events={5: [_owner_event()]},
    )
    steps = plan(facts(gh, REQUIRED))
    assert [(s.action, s.override) for s in steps] == [("merge", "o")]
    apply(gh, steps, "run")
    assert ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": _sha(5)}) in gh.writes
    assert any(OVERRIDE in comment for comment in gh.comments[5])
    # The label is gone with the merge, so it cannot release a second one.
    assert (
        "DELETE",
        "/issues/5/labels/pr%2Fhold-override",
        None,
    ) in gh.writes


def test_an_override_from_another_login_does_not_merge() -> None:
    gh = FakeGitHub(
        [_api_pull(5, labels=["type/feature", OVERRIDE])],
        state=_state(2),
        events={5: [{**_owner_event(), "actor": {"login": "someone"}}]},
    )
    steps = plan(facts(gh, REQUIRED))
    assert _actions(steps) == [("throttled", 5)]
    assert "owner account" in steps[0].reason


def test_the_state_is_re_read_before_a_throttled_merge() -> None:
    """A red night seeded while the run merged other PRs still stops this feature PR (#2067)."""
    gh = FakeGitHub([_api_pull(5, labels=["type/feature"])])
    steps = plan(facts(gh, REQUIRED))
    assert _actions(steps) == [("merge", 5)]
    gh.state = _state(2)
    apply(gh, steps, "run", throttle_read=lambda: throttle(gh))
    assert not any(path.endswith("/merge") for _, path, _ in gh.writes)


def test_a_throttled_step_writes_nothing() -> None:
    gh = FakeGitHub([_api_pull(5, labels=["type/feature"])], state=_state(2))
    apply(gh, plan(facts(gh, REQUIRED)), "run")
    assert gh.writes == []


def test_the_throttle_reads_the_title_when_the_marker_was_lost() -> None:
    gh = FakeGitHub(
        [], state={"number": 99, "title": "Nightly red streak (4)", "body": "no marker"}
    )
    assert throttle(gh) == Throttle(4)
    assert throttle(gh).active


def test_no_state_issue_names_no_throttle() -> None:
    gh = FakeGitHub([])
    assert ci_merge.throttle(gh) == Throttle()
    assert not Throttle().active
