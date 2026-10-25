"""Smoke the API -> offline policy adapter without GitHub/network access."""

from __future__ import annotations

from typing import Any

from scripts.ci_api import hygiene


class FakeApi:
    """Deterministic read-only PR and issue metadata."""

    repo = "Jianyu010/PPMA"

    def __init__(self, body: str, files: list[dict[str, str]]) -> None:
        self.body = body
        self.files = files

    def json(self, path: str) -> dict[str, Any]:
        if path == "/pulls/99":
            return {
                "title": "ci(hygiene): policy",
                "body": self.body,
                "changed_files": len(self.files),
                "commits": 0,
                "head": {"sha": "abc"},
                "base": {"ref": "main", "sha": "baseabc"},
            }
        if path == "/issues/42":
            return {"labels": [{"name": "type/feature"}]}
        raise AssertionError(path)

    def pages(self, path: str) -> list[dict[str, Any]]:
        if path == "/pulls/99/files":
            return self.files
        if path == "/pulls/99/commits":
            return []
        if path == "/pulls/99/reviews":
            return []
        raise AssertionError(path)


def test_real_case_path_from_api_satisfies_feature_policy(capsys: Any) -> None:
    api = FakeApi(
        "Closes #42\nUse cases: updated core-confidence/clear-command",
        [
            {
                "filename": "tests/scenarios/core-confidence/cases/clear-command/case.yaml",
                "status": "modified",
            }
        ],
    )
    assert hygiene(api, 99) == 0
    assert "scenario policy" not in capsys.readouterr().out


def test_deleted_case_from_api_warns(capsys: Any) -> None:
    api = FakeApi(
        "Closes #42\nUse cases: updated core-confidence/clear-command",
        [
            {
                "filename": "tests/scenarios/core-confidence/cases/clear-command/case.yaml",
                "status": "removed",
            }
        ],
    )
    assert hygiene(api, 99) == 0
    output = capsys.readouterr().out
    assert "deletion loses retirement history" in output
    assert "Closing feature" in output
