"""Network-free adversarial GitHub review/issue metadata tests for #1292."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.ci_hygiene_metadata import gather


class ApiError(Exception):
    """Simulated GitHub read failure."""


class FakeApi:
    """Exact in-memory responses, no network or credentials."""

    repo = "Jianyu010/PPMA"

    def __init__(
        self, *, reviews: list[dict[str, Any]] | None = None, role: str = "maintain"
    ) -> None:
        self.reviews = reviews or []
        self.role = role
        self.fail: set[str] = set()

    def json(self, path: str) -> dict[str, Any]:
        if path in self.fail:
            raise ApiError(path)
        if path.startswith("/issues/"):
            return {"labels": [{"name": "type/feature"}]}
        if path.startswith("/collaborators/"):
            return {"permission": self.role}
        raise AssertionError(path)

    def pages(self, path: str) -> list[dict[str, Any]]:
        if path in self.fail:
            raise ApiError(path)
        assert path == "/pulls/99/reviews"
        return self.reviews


def review(
    user: str = "maintainer",
    *,
    sha: str = "abc",
    state: str = "APPROVED",
    kind: str = "User",
    submitted: str = "2026-10-25T00:00:00Z",
) -> dict[str, Any]:
    return {
        "user": {"login": user, "type": kind},
        "commit_id": sha,
        "state": state,
        "submitted_at": submitted,
        "id": 1,
    }


def get(api: FakeApi, *, need_approval: bool = True) -> tuple[dict[int, set[str] | None], bool]:
    return gather(
        api,
        closing={42},
        pr=99,
        head_sha="abc",
        need_approval=need_approval,
        api_error=ApiError,
    )


@pytest.mark.parametrize(
    ("actor", "kind", "role", "sha", "expected"),
    [
        ("Jianyu010", "User", "write", "abc", True),
        ("maintainer", "User", "maintain", "abc", True),
        ("maintainer", "User", "admin", "abc", True),
        ("maintainer", "User", "write", "abc", False),
        ("maintainer", "User", "maintain", "old", False),
        ("opencode[bot]", "Bot", "maintain", "abc", False),
    ],
)
def test_only_current_head_maintainer_approval_counts(
    actor: str, kind: str, role: str, sha: str, expected: bool
) -> None:
    api = FakeApi(reviews=[review(actor, sha=sha, kind=kind)], role=role)
    assert get(api)[1] is expected


def test_latest_review_supersedes_earlier_approval() -> None:
    api = FakeApi(
        reviews=[
            review(submitted="2026-10-24T00:00:00Z"),
            review(state="CHANGES_REQUESTED", submitted="2026-10-25T00:00:00Z"),
        ]
    )
    assert get(api)[1] is False


def test_issue_read_failure_is_unknown_not_bug() -> None:
    api = FakeApi()
    api.fail.add("/issues/42")
    assert get(api) == ({42: None}, False)


def test_permission_and_review_read_failures_do_not_grant_approval() -> None:
    api = FakeApi(reviews=[review()])
    api.fail.add("/collaborators/maintainer/permission")
    assert get(api)[1] is False
    api.fail.clear()
    api.fail.add("/pulls/99/reviews")
    assert get(api)[1] is False


def test_approval_lookup_is_not_needed_without_exception() -> None:
    api = FakeApi(reviews=[review()])
    api.fail.add("/pulls/99/reviews")
    assert get(api, need_approval=False)[1] is False
