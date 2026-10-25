"""Fail-closed, zero-network reservoir closing-keyword tests (#1292)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.ci_api import ApiError, hygiene


class FakeApi:
    """Only requested PR metadata endpoints are simulated."""

    repo = "Jianyu010/PPMA"

    def __init__(
        self,
        *,
        message: str | None = "Refs #1370",
        title: str = "ci(hygiene): valid",
        reported_commits: int = 1,
    ) -> None:
        self.message = message
        self.title = title
        self.reported_commits = reported_commits

    def json(self, path: str) -> dict[str, Any]:
        assert path == "/pulls/99"
        return {
            "title": self.title,
            "body": "Part of #1292\nUse cases: not needed, because CI only",
            "changed_files": 0,
            "commits": self.reported_commits,
            "head": {"sha": "abc"},
            "base": {"ref": "main", "sha": "base"},
        }

    def pages(self, path: str) -> list[dict[str, Any]]:
        if path == "/pulls/99/files":
            return []
        if path == "/pulls/99/commits":
            return [{"commit": {"message": self.message}}]
        raise AssertionError(path)


@pytest.mark.parametrize("keyword", ["Closes", "Fixes", "Resolves"])
def test_commit_closing_reservoir_is_hard_error(
    keyword: str, capsys: Any
) -> None:
    assert hygiene(FakeApi(message=f"{keyword} #1370"), 99) == 1
    assert "Protected scenario reservoir #1370" in capsys.readouterr().out


def test_title_closing_reservoir_is_hard_error(capsys: Any) -> None:
    assert hygiene(FakeApi(title="ci(hygiene): Closes #1370"), 99) == 1
    assert "Protected scenario reservoir #1370" in capsys.readouterr().out


@pytest.mark.parametrize(
    "message", ["Refs #1370", "Part of #1370", "Closes other/repo#1370"]
)
def test_nonclosing_keywords_allowed(message: str, capsys: Any) -> None:
    assert hygiene(FakeApi(message=message), 99) == 0
    assert "Protected scenario reservoir #1370" not in capsys.readouterr().out


def test_truncated_commits_fail_closed() -> None:
    with pytest.raises(ApiError, match="commit list incomplete"):
        hygiene(FakeApi(reported_commits=2), 99)


def test_missing_message_fails_closed() -> None:
    with pytest.raises(ApiError, match="commit without a message"):
        hygiene(FakeApi(message=None), 99)
