"""Offline OpenCode F3/F5/F7/F8 regression tests for #1292."""

from __future__ import annotations

from typing import Any

from scripts.ci_hygiene import _declared_fixture, _reason_is_meaningful, closing_issues
from scripts.ci_hygiene_metadata import gather


class FakeApiError(Exception):
    """Simulated read failure."""


class FakeApi:
    """Only allow exact local read-only API calls."""

    repo = "Jianyu010/PPMA"

    def json(self, path: str) -> dict[str, Any]:
        if path == "/issues/42":
            return {"labels": [{"name": "type/feature"}]}
        if path == "/collaborators/maintainer/permission":
            return {"permission": "write", "role_name": "maintain"}
        raise AssertionError(path)

    def pages(self, path: str) -> list[dict[str, Any]]:
        assert path == "/pulls/99/reviews"
        return [
            {
                "id": 1,
                "submitted_at": "2026-10-25T00:00:00Z",
                "state": "APPROVED",
                "commit_id": "abc",
                "user": {"login": "maintainer", "type": "User"},
            },
            {
                "id": 2,
                "submitted_at": "2026-10-25T01:00:00Z",
                "state": "COMMENTED",
                "commit_id": "abc",
                "user": {"login": "maintainer", "type": "User"},
            },
        ]


def test_comment_review_preserves_approval() -> None:
    _, approved = gather(
        FakeApi(),
        closing={42},
        pr=99,
        head_sha="abc",
        need_approval=True,
        api_error=FakeApiError,
    )
    assert approved


def test_reason_substrings_are_not_placeholders() -> None:
    assert _reason_is_meaningful("replaces deprecated fixture")
    assert _reason_is_meaningful("covers >3 platforms with one invariant")
    assert not _reason_is_meaningful("<reason>")


def test_yaml_flow_fixture_with_comment() -> None:
    text = "fixtures: [fixtures/payload.json]  # synthetic only\n"
    assert _declared_fixture(text, "fixtures/payload.json")
    assert not _declared_fixture(text, "fixtures/other.json")


def test_none_body_has_no_closing_keyword() -> None:
    assert closing_issues(None, "Jianyu010/PPMA") == set()
