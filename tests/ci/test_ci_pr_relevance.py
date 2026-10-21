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
    MergeHistory,
    linked_issues,
    relevance_problems,
)

OPENED = "2026-10-15T00:00:00Z"
REVIEWED = "2026-10-17T00:00:00Z"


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

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append(path)
        if method == "POST" and path.endswith("/graphql"):
            assert body is not None
            number = int(body["variables"]["number"])
            return {"data": {"repository": {"issue": {"lastEditedAt": self.edits.get(number)}}}}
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


def issue_event(name: str, date: str) -> dict[str, Any]:
    return {"event": name, "created_at": date, "label": {"name": "type/enhancement"}}


def test_links_are_scoped_and_parsed_once() -> None:
    assert linked_issues(
        "Part of #17, Closes owner/project#17, Fixes other/repo#88. refs #4",
        "owner/project",
    ) == {17, 4}


def test_under_five_merges_and_unchanged_issue_passes() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 4
    assert relevance_problems(gh, pr()) == []


def test_five_merges_stale_regardless_of_pr_age() -> None:
    gh = FakeGitHub()
    gh.issues[17] = {"created_at": "2026-10-01T00:00:00Z"}
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 5
    assert "5+ PRs" in relevance_problems(gh, pr())[0]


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
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 5
    assert "5+ PRs" in relevance_problems(gh, pr(attested=True))[0]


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


def test_bot_or_nonmaintainer_label_is_not_attestation() -> None:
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
    assert "no maintainer" in relevance_problems(gh, pr(attested=True))[0]
    gh.events[23][0]["actor"]["login"] = "user"
    gh.permission = "write"
    assert "no maintainer" in relevance_problems(gh, pr(attested=True))[0]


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
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 5
    assert "5+ PRs" in relevance_problems(gh, pr())[0]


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
    gh.merges = [merge("2026-10-18T00:00:00Z")] * 5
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
        lambda gh, pull: ["5+ PRs merged; renew attestation"],
    )
    assert "renew attestation" in str(still_mergeable(cast(GitHub, GH()), 23, "a" * 40))
