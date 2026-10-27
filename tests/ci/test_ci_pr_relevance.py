"""Offline relevance-gate tests: merge volume, Issue changes and human attestation (#924)."""

from __future__ import annotations

import urllib.error
from email.message import Message
from typing import Any, cast

import pytest

from scripts import ci_gate
from scripts.ci_gate import GitHub
from scripts.ci_merge import still_mergeable
from scripts.ci_pr_relevance import (
    ATTEST,
    MERGE_THRESHOLD,
    MergeHistory,
    checkpoint,
    is_recheckable,
    is_stale_verdict,
    linked_issues,
    relevance_problems,
)

OPENED = "2026-10-15T00:00:00Z"
REVIEWED = "2026-10-17T00:00:00Z"
AI_AT = "2026-10-19T00:00:00Z"


class FakeGitHub:
    repo = "owner/project"

    def __init__(self) -> None:
        self.merges: list[dict[str, Any]] = []
        self.issues: dict[int, dict[str, Any]] = {}
        self.events: dict[int, list[dict[str, Any]]] = {}
        self.permission = "maintain"
        self.calls: list[str] = []
        self.committed = "2026-10-16T00:00:00Z"
        self.edits: dict[int, str] = {}
        self.bodies: dict[int, list[dict[str, Any]]] = {}
        self.unreadable_bodies = False
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.review_runs: dict[str, list[dict[str, Any]]] = {}

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append(path)
        if method == "POST" and path.endswith("/graphql"):
            assert body is not None
            number = int(body["variables"]["number"])
            if "userContentEdits" not in str(body["query"]):
                return {"data": {"repository": {"issue": {"lastEditedAt": self.edits.get(number)}}}}
            if self.unreadable_bodies:
                return {"data": {"repository": {"issue": {"userContentEdits": None}}}}
            nodes = self.bodies.get(number, [])
            return {
                "data": {
                    "repository": {
                        "issue": {"userContentEdits": {"totalCount": len(nodes), "nodes": nodes}}
                    }
                }
            }
        assert method == "GET"
        if path.startswith("/pulls?state=closed"):
            return self.merges
        if path.startswith("/issues/"):
            issue = self.issues[int(path.split("/")[2])]
            return {"updated_at": issue.get("created_at"), **issue}
        if path.startswith("/commits/"):
            return {"commit": {"committer": {"date": self.committed}}}
        raise AssertionError(path)

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        if key == "workflow_runs":
            sha = path.split("head_sha=")[1].split("&")[0]
            return self.review_runs.get(sha, [])
        if path.endswith("/reviews"):
            return self.reviews.get(int(path.split("/")[2]), [])
        assert key is None
        return self.events.get(int(path.split("/")[2]), [])

    def role(self, user: str) -> str:
        return self.permission


def pr(*, linked: str = "Part of #17", attested: bool = False) -> dict[str, Any]:
    return {
        "number": 23,
        "created_at": OPENED,
        "body": linked,
        "labels": [{"name": ATTEST}] if attested else [],
        "head": {"sha": "a" * 40},
        "state": "open",
    }


def merge(date: str) -> dict[str, str]:
    return {"merged_at": date, "updated_at": date}


def ai_run(sha: str = "a" * 40, **over: Any) -> dict[str, Any]:
    return {
        "event": "pull_request_target",
        "head_sha": sha,
        "conclusion": "success",
        "run_started_at": "2026-10-18T23:00:00Z",
        "updated_at": "2026-10-19T01:00:00Z",
        **over,
    }


def ai_review(
    verdict: str = "current",
    sha: str = "a" * 40,
    at: str = AI_AT,
    reason: str = "",
    author: str = ci_gate.REVIEW_AUTHOR,
) -> dict[str, Any]:
    if verdict == "stale":
        line = f"**Relevance: ⚠️ may be stale: {reason}**"
    elif verdict == "current":
        line = "**Relevance: ✅ still applies to current main and its linked Issues.**"
    else:
        line = "**Relevance: not judged.**"
    body = (
        "### OpenCode review\n\n**Verdict: ✅ no blocking findings.**\n"
        f"{line}\n\n<!-- opencode-review:sha={sha} -->\n"
        f"<!-- opencode-review:relevance={verdict} since={at} -->"
    )
    return {"user": {"login": author}, "body": body, "submitted_at": at}


def issue_event(name: str, date: str) -> dict[str, Any]:
    return {"event": name, "created_at": date, "label": {"name": "type/enhancement"}}


def test_links_are_scoped_and_parsed_once() -> None:
    assert linked_issues(
        "Part of #17, Closes owner/project#17, Fixes other/repo#88. refs #4",
        "owner/project",
    ) == {17, 4}


def test_under_the_threshold_and_unchanged_issue_passes() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 4
    assert relevance_problems(gh, pr()) == []


def test_threshold_merges_are_stale_regardless_of_pr_age() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.merges = [merge("2026-10-18T00:00:00Z")] * MERGE_THRESHOLD
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr())[0]


@pytest.mark.parametrize(
    "name",
    [
        "edited",
        "reopened",
        "closed",
        "labeled",
        "unlabeled",
        "assigned",
        "milestoned",
        "demilestoned",
    ],
)
def test_any_linked_issue_state_change_requires_renewal(name: str) -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.events[17] = [issue_event(name, "2026-10-16T00:00:00Z")]
    assert "Issue #17 changed" in relevance_problems(gh, pr())[0]


def test_issue_comment_and_cross_reference_are_not_state_changes() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.events[17] = [
        issue_event("commented", "2026-10-16T00:00:00Z"),
        issue_event("cross-referenced", "2026-10-17T00:00:00Z"),
    ]
    assert relevance_problems(gh, pr()) == []


def test_maintainer_approval_after_changes_resets_merge_budget() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.events[17] = [issue_event("labeled", "2026-10-16T00:00:00Z")]
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": REVIEWED,
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    gh.merges = [merge("2026-10-16T01:00:00Z")] * 8
    assert relevance_problems(gh, pr(attested=True)) == []
    gh.merges = [merge("2026-10-18T00:00:00Z")] * MERGE_THRESHOLD
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr(attested=True))[0]


def test_old_label_without_new_human_approval_cannot_clear_issue_update() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.events[17] = [issue_event("reopened", "2026-10-19T00:00:00Z")]
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": REVIEWED,
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    assert relevance_problems(gh, pr(attested=True))


def test_bot_or_nonmaintainer_label_neither_attests_nor_blocks() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": REVIEWED,
            "label": {"name": ATTEST},
            "actor": {"login": "github-actions[bot]"},
        }
    ]
    # The label is optional (#1027): unattested, the PR is judged as if it had none.
    assert relevance_problems(gh, pr(attested=True)) == relevance_problems(gh, pr())
    assert checkpoint(gh, pr(attested=True)) == OPENED
    gh.events[23][0]["actor"]["login"] = "user"
    gh.permission = "write"
    assert relevance_problems(gh, pr(attested=True)) == relevance_problems(gh, pr())


def test_missing_linked_issue_fails_closed() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {}
    assert "cannot be verified" in relevance_problems(gh, pr())[0]


def test_pr_number_is_not_issue_and_missing_link_affects_one_pr() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"pull_request": {"url": "url"}}
    assert relevance_problems(gh, pr()) == []
    assert "cannot be verified" in relevance_problems(gh, pr(linked="Part of #88"))[0]
    assert relevance_problems(gh, pr()) == []


def test_missing_pr_created_at_fails_closed() -> None:
    gh = FakeGitHub()
    assert "creation time" in relevance_problems(gh, {"number": 23})[0]


def test_new_head_after_human_attestation_is_stale() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": REVIEWED,
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    gh.committed = "2026-10-18T00:00:00Z"
    assert "head changed" in relevance_problems(gh, pr(attested=True))[0]


def test_force_push_of_old_commit_invalidates_attestation() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": REVIEWED,
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        },
        {"event": "head_ref_force_pushed", "created_at": "2026-10-18T00:00:00Z"},
    ]
    assert "force-pushed" in relevance_problems(gh, pr(attested=True))[0]


def test_status_labels_and_progress_comments_do_not_invalidate_siblings() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.events[17] = [
        {"event": "labeled", "created_at": REVIEWED, "label": {"name": "status/claimed"}},
        {"event": "commented", "created_at": REVIEWED, "actor": {"login": "bot"}},
    ]
    assert relevance_problems(gh, pr()) == []
    assert relevance_problems(gh, {**pr(), "number": 24}) == []
    assert [x for x in gh.calls if x.startswith("/pulls?")] == [
        "/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=100&page=1"
    ] * 2


def test_body_edit_without_timeline_event_invalidates_but_comment_does_not() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED, "updated_at": "2026-10-16T03:00:00Z"}
    gh.events[17] = [issue_event("commented", "2026-10-16T03:00:00Z")]
    assert relevance_problems(gh, pr()) == []
    gh.edits[17] = "2026-10-16T02:00:00Z"
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_shared_issue_progress_reuses_edit_snapshot_without_repeated_graphql() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED, "updated_at": "2026-10-16T03:00:00Z"}
    gh.events[17] = [issue_event("commented", "2026-10-16T03:00:00Z")]
    history = MergeHistory(gh)
    assert relevance_problems(gh, pr(), history=history) == []
    assert relevance_problems(gh, {**pr(), "number": 24}, history=history) == []
    assert sum(path.endswith("/graphql") for path in gh.calls) == 1


def test_missing_graphql_edit_data_blocks_only_affected_pr() -> None:
    class Missing(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "POST" and path.endswith("/graphql"):
                return {"data": {"repository": {"issue": None}}}
            return super().call(method, path, body)

    gh = Missing()
    gh.issues[17] = {"created_at": OPENED, "updated_at": REVIEWED}
    assert "body-edit evidence unavailable" in relevance_problems(gh, pr())[0]


TRACKER = "## Gaps\n\n- [ ] lane A\n- [x] lane B\n"
TICKED = "## Gaps\n\n- [x] lane A\n- [x] lane B\n"
EDITED = "2026-10-16T02:00:00Z"
BEFORE = "2026-10-14T00:00:00Z"  # strictly before the checkpoint, so it can be the baseline


def snapshots(before: str, after: str, *, at: str = EDITED) -> list[dict[str, Any]]:
    """The edit history GraphQL returns: the body after each edit, newest first."""
    return [
        {"editedAt": at, "deletedAt": None, "diff": after},
        {"editedAt": BEFORE, "deletedAt": None, "diff": before},
    ]


def edited_issue(gh: FakeGitHub, bodies: list[dict[str, Any]]) -> None:
    """An Issue whose body changed after the PR was opened, without a timeline event."""
    gh.issues[17] = {
        "created_at": OPENED,
        "updated_at": "2026-10-16T03:00:00Z",
        "body": bodies[0]["diff"],  # REST returns the current body, as GraphQL's newest snapshot
    }
    gh.events[17] = [issue_event("commented", "2026-10-16T03:00:00Z")]
    gh.edits[17] = EDITED
    gh.bodies[17] = bodies


def test_a_history_that_does_not_end_at_the_rest_body_fails_closed() -> None:
    """GraphQL may lag REST; the snapshots then prove nothing about the body the gate read."""
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    gh.issues[17]["body"] = TRACKER.replace("lane B", "lane B (rewritten)")
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_an_edit_at_the_checkpoint_second_is_compared_not_assumed() -> None:
    """A requirement change in the checkpoint's own second is not hidden as the baseline."""
    gh = FakeGitHub()
    requirement = TRACKER.replace("lane B", "lane B (rewritten)")
    ticked = requirement.replace("- [ ] lane A", "- [x] lane A")
    edited_issue(
        gh,
        [
            {"editedAt": EDITED, "deletedAt": None, "diff": ticked},
            {"editedAt": OPENED, "deletedAt": None, "diff": requirement},
            {"editedAt": BEFORE, "deletedAt": None, "diff": TRACKER},
        ],
    )
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_a_tick_at_the_checkpoint_second_is_still_exempt() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    gh.bodies[17].insert(1, {"editedAt": OPENED, "deletedAt": None, "diff": TICKED})
    assert relevance_problems(gh, pr()) == []


def test_a_ticked_box_does_not_send_sibling_prs_back_to_review() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    assert relevance_problems(gh, pr()) == []


def test_unticking_a_box_is_also_progress_not_a_requirement_change() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TICKED, TRACKER))
    assert relevance_problems(gh, pr()) == []


def test_an_edit_with_a_tick_and_a_new_requirement_still_invalidates() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED.replace("lane B", "lane B (blocked on #18)")))
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_a_reordered_or_renamed_line_is_not_checkbox_only() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, "## Gaps\n\n- [ ] lane B\n- [ ] lane A\n"))
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_a_requirement_edit_reverted_before_the_end_still_invalidates() -> None:
    """Endpoints alone would call this checkbox-only: the reverted edit left no trace there."""
    gh = FakeGitHub()
    blocked = TICKED.replace("lane A", "lane A (blocked)")
    edited_issue(
        gh,
        [
            {"editedAt": "2026-10-16T05:00:00Z", "deletedAt": None, "diff": TICKED},
            {"editedAt": "2026-10-16T04:00:00Z", "deletedAt": None, "diff": blocked},
            {"editedAt": EDITED, "deletedAt": None, "diff": TICKED},
            {"editedAt": BEFORE, "deletedAt": None, "diff": TRACKER},
        ],
    )
    gh.edits[17] = "2026-10-16T05:00:00Z"
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_each_tick_of_a_multi_edit_history_is_still_exempt() -> None:
    """The per-edit comparison must not turn two separate ticks into a requirement change."""
    gh = FakeGitHub()
    base = "## Gaps\n\n- [ ] lane A\n- [ ] lane B\n"
    middle = "## Gaps\n\n- [x] lane A\n- [ ] lane B\n"
    last = "## Gaps\n\n- [x] lane A\n- [x] lane B\n"
    edited_issue(
        gh,
        [
            {"editedAt": "2026-10-16T05:00:00Z", "deletedAt": None, "diff": last},
            {"editedAt": "2026-10-16T04:00:00Z", "deletedAt": None, "diff": middle},
            {"editedAt": EDITED, "deletedAt": None, "diff": base},
            {"editedAt": BEFORE, "deletedAt": None, "diff": base},
        ],
    )
    gh.edits[17] = "2026-10-16T05:00:00Z"
    assert relevance_problems(gh, pr()) == []


def test_no_snapshot_of_the_body_at_the_checkpoint_fails_closed() -> None:
    gh = FakeGitHub()
    edited_issue(gh, [{"editedAt": EDITED, "deletedAt": None, "diff": TICKED}])
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_a_deleted_edit_between_the_checkpoint_and_now_fails_closed() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    gh.bodies[17].insert(
        1, {"editedAt": "2026-10-16T02:30:00Z", "deletedAt": EDITED, "diff": TICKED}
    )
    assert "requirements edited" in relevance_problems(gh, pr())[0]


def test_unreadable_edit_snapshots_block_the_pr() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    gh.unreadable_bodies = True
    assert "body-edit evidence unavailable" in relevance_problems(gh, pr())[0]


def test_the_edit_snapshots_are_read_once_per_sweep() -> None:
    gh = FakeGitHub()
    edited_issue(gh, snapshots(TRACKER, TICKED))
    history = MergeHistory(gh)
    assert relevance_problems(gh, pr(), history=history) == []
    assert relevance_problems(gh, {**pr(), "number": 24}, history=history) == []
    assert sum(path.endswith("/graphql") for path in gh.calls) == 2


def test_an_unedited_issue_costs_no_snapshot_read() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED, "updated_at": "2026-10-16T03:00:00Z"}
    gh.events[17] = [issue_event("commented", "2026-10-16T03:00:00Z")]
    assert relevance_problems(gh, pr()) == []
    assert sum(path.endswith("/graphql") for path in gh.calls) == 1


def test_dependency_chain_material_change_cycles_and_casual_reference() -> None:
    gh = FakeGitHub()
    gh.issues = {
        17: {"created_at": OPENED, "body": "Depends on: #18; refs #99"},
        18: {"created_at": OPENED, "body": "Blocked by: #19"},
        19: {"created_at": OPENED, "body": "Depends on: #17"},
    }
    assert relevance_problems(gh, pr()) == []
    assert "/issues/99" not in gh.calls
    gh.events[19] = [issue_event("edited", REVIEWED)]
    assert "#19 changed" in relevance_problems(gh, pr())[0]


def test_dependency_external_broken_and_bounded_graph() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED, "body": "Blocked by: other/repo#123"}
    assert "external dependency" in relevance_problems(gh, pr())[0]
    gh.issues[17]["body"] = "Depends on: #18"
    assert "#18 cannot be verified" in relevance_problems(gh, pr())[0]
    gh.issues.update(
        {i: {"created_at": OPENED, "body": f"Depends on: #{i + 1}"} for i in range(18, 25)}
    )
    assert "depth limit" in relevance_problems(gh, pr())[0]


def test_merge_history_cached_in_sweep_but_new_preflight_reads_again() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    history = MergeHistory(gh)
    assert relevance_problems(gh, pr(), history=history) == []
    assert relevance_problems(gh, {**pr(), "number": 24}, history=history) == []
    assert len([x for x in gh.calls if x.startswith("/pulls?")]) == 1
    gh.merges = [merge("2026-10-18T00:00:00Z")] * MERGE_THRESHOLD
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr())[0]


def test_missing_merge_data_is_blocking_only_for_affected_pr() -> None:
    class Missing(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if path.startswith("/pulls?"):
                raise urllib.error.HTTPError("url", 403, "rate limit", Message(), None)
            return super().call(method, path, body)

    gh = Missing()
    gh.issues[17] = {"created_at": OPENED}
    assert "merge history could not be verified" in relevance_problems(gh, pr())[0]


@pytest.mark.parametrize("action", ["labeled", "unlabeled"])
def test_renewed_attestation_rechecks_ready_route(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(
        ci_gate,
        "finish",
        lambda gh, number, sha, result, url, required: calls.append((number, sha)),
    )
    event = {
        "action": action,
        "label": {"name": ATTEST},
        "pull_request": {"number": 23, "head": {"sha": "a" * 40}, "labels": [{"name": "ready"}]},
    }
    assert ci_gate.guard(cast(GitHub, object()), event, ["check"], "run-url") is False
    assert calls == [(23, "a" * 40)]


def test_no_issue_link_does_not_fake_a_fresh_attestation() -> None:
    gh = FakeGitHub()
    gh.merges = [merge("2026-10-18T00:00:00Z")] * MERGE_THRESHOLD
    assert relevance_problems(gh, pr(linked=""))


def test_merge_preflight_rechecks_even_a_green_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    class GH:
        def call(self, method: str, path: str, body: Any = None) -> Any:
            assert method == "GET"
            assert path == "/pulls/23"
            return {
                "state": "open",
                "draft": False,
                "base": {"ref": "main"},
                "head": {"sha": "a" * 40},
                "labels": [],
                "created_at": OPENED,
            }

    monkeypatch.setattr(
        "scripts.ci_pr_relevance.relevance_problems",
        lambda gh, pull: [f"{MERGE_THRESHOLD}+ PRs merged; renew attestation"],
    )
    assert "renew attestation" in str(still_mergeable(cast(GitHub, GH()), 23, "a" * 40))


def _stale_pr() -> FakeGitHub:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.merges = [merge("2026-10-18T00:00:00Z")] * MERGE_THRESHOLD
    return gh


def test_ai_current_review_after_the_threshold_merges_clears_staleness() -> None:
    gh = _stale_pr()
    gh.reviews[23] = [ai_review()]
    gh.review_runs["a" * 40] = [ai_run()]
    assert relevance_problems(gh, pr()) == []
    # The verdict stands for what the reviewer read: its run's start, not the submission.
    assert checkpoint(gh, pr()) == ai_run()["run_started_at"]


def test_ai_current_review_on_an_old_head_does_not_clear_staleness() -> None:
    gh = _stale_pr()
    gh.reviews[23] = [ai_review(sha="b" * 40)]
    gh.review_runs["b" * 40] = [ai_run(sha="b" * 40)]
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr())[0]


@pytest.mark.parametrize(
    "run",
    [
        {"event": "push"},
        {"conclusion": "failure"},
        {"run_started_at": "2026-10-19T02:00:00Z"},
        {"updated_at": "2026-10-18T22:00:00Z"},
    ],
)
def test_a_review_not_produced_by_the_review_run_in_its_window_does_not_count(
    run: dict[str, Any],
) -> None:
    gh = _stale_pr()
    gh.reviews[23] = [ai_review()]
    gh.review_runs["a" * 40] = [{**ai_run(), **run}]
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr())[0]


def test_ai_stale_review_blocks_naming_its_reason() -> None:
    gh = _stale_pr()
    gh.reviews[23] = [ai_review("stale", reason="newer work in #55 already does this")]
    gh.review_runs["a" * 40] = [ai_run()]
    problems = relevance_problems(gh, pr())
    assert "judged this PR stale" in problems[0]
    assert "newer work in #55 already does this" in problems[0]


def test_a_maintainer_label_still_clears_the_threshold_merges() -> None:
    gh = _stale_pr()
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": AI_AT,
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    assert relevance_problems(gh, pr(attested=True)) == []
    assert checkpoint(gh, pr(attested=True)) == AI_AT


def test_only_merge_and_issue_staleness_are_recheckable() -> None:
    assert is_recheckable(
        f"{MERGE_THRESHOLD}+ PRs merged since the last relevance review; "
        "the OpenCode review re-checks it automatically"
    )
    assert is_recheckable(
        "linked Issue #17 changed since the last relevance review; "
        "the OpenCode review re-checks it automatically"
    )
    assert is_recheckable("linked Issue #17 requirements edited since the last relevance review")
    assert not is_recheckable("the OpenCode relevance re-check judged this PR stale: x")
    assert not is_recheckable(f"PR head changed after the last `{ATTEST}` confirmation")
    assert not is_recheckable("merge history could not be verified (HTTPError)")


def test_ai_stale_review_fails_a_pr_below_the_threshold() -> None:
    # F1: the reviewer deeming the head not related fails it, however few merges landed.
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.reviews[23] = [ai_review("stale", reason="#55 already does this")]
    gh.review_runs["a" * 40] = [ai_run()]
    assert "judged this PR stale: #55 already does this" in relevance_problems(gh, pr())[0]
    # A maintainer label newer than the verdict overrides it.
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": "2026-10-19T12:00:00Z",
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    gh.committed = "2026-10-18T00:00:00Z"
    assert relevance_problems(gh, pr(attested=True)) == []


def test_a_stale_reason_quoting_a_recheckable_problem_is_still_a_stale_verdict() -> None:
    # F3: the reason is model text; it cannot turn the failure into a re-check request.
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    quoted = f"{MERGE_THRESHOLD}+ PRs merged since the last relevance review"
    gh.reviews[23] = [ai_review("stale", reason=quoted)]
    gh.review_runs["a" * 40] = [ai_run()]
    problem = relevance_problems(gh, pr())[0]
    assert is_stale_verdict(problem)
    assert not is_recheckable(problem)


@pytest.mark.parametrize("error", [urllib.error.URLError("reset"), TimeoutError("slow")])
def test_an_unreadable_ai_verdict_is_no_attestation_not_a_crash(error: Exception) -> None:
    # F13: a network error reading reviews leaves this PR unattested; the sweep goes on.
    gh = _stale_pr()

    def pages(path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        if key == "workflow_runs" or path.endswith("/reviews"):
            raise error
        return gh.events.get(int(path.split("/")[2]), [])

    gh.pages = pages  # type: ignore[method-assign]  # a fake whose reads fail
    assert f"{MERGE_THRESHOLD}+ PRs" in relevance_problems(gh, pr())[0]


def test_a_newer_unknown_verdict_does_not_hide_a_stale_one() -> None:
    # F15: only a decided verdict counts; `unknown` neither attests nor clears `stale`.
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.reviews[23] = [
        ai_review("stale", reason="#55 already does this"),
        ai_review("unknown", at="2026-10-19T00:30:00Z"),
    ]
    gh.review_runs["a" * 40] = [ai_run()]
    assert is_stale_verdict(relevance_problems(gh, pr())[0])


def test_a_label_added_while_the_stale_re_check_ran_does_not_override_it() -> None:
    # #1422 F1: the verdict's submission, not its run's start, is what a label must postdate.
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": OPENED}
    gh.reviews[23] = [ai_review("stale", reason="#55 already does this")]
    gh.review_runs["a" * 40] = [ai_run()]  # started 2026-10-18T23:00, review at AI_AT
    gh.events[23] = [
        {
            "event": "labeled",
            "created_at": "2026-10-18T23:30:00Z",
            "label": {"name": ATTEST},
            "actor": {"login": "maintainer"},
        }
    ]
    gh.committed = "2026-10-18T00:00:00Z"
    assert is_stale_verdict(relevance_problems(gh, pr(attested=True))[0])


def test_overlapping_review_runs_checkpoint_at_the_earlier_start() -> None:
    # #1423 F4: two successful runs on one head both span the submission; the later-starting
    # one may not have posted it, so the checkpoint must not pass what the earlier one read.
    gh = _stale_pr()
    gh.reviews[23] = [ai_review()]
    early = ai_run(run_started_at="2026-10-18T22:00:00Z")
    gh.review_runs["a" * 40] = [ai_run(), early]
    assert checkpoint(gh, pr()) == early["run_started_at"]
