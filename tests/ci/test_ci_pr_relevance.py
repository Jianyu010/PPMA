"""Offline relevance-gate tests: merge volume, Issue changes and human attestation (#924)."""

from __future__ import annotations

from typing import Any, cast

import pytest

from scripts.ci_gate import GitHub
from scripts.ci_merge import still_mergeable
from scripts.ci_pr_relevance import ATTEST, linked_issues, relevance_problems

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

    def call(self, method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        self.calls.append(path)
        if path.startswith("/pulls?state=closed"):
            return self.merges
        if path.startswith("/issues/"):
            return self.issues[int(path.split("/")[2])]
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


def issue_event(name: str, date: str) -> dict[str, str]:
    return {"event": name, "created_at": date}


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
    with pytest.raises(ValueError, match="cannot be verified"):
        relevance_problems(gh, pr())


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
