"""Offline regressions for feature-closing keywords beyond PR body (#1292)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scripts import ci_api
from scripts.ci_hygiene import ScenarioPolicyContext, check, use_case_declaration

BODY = "Part of #1292\nUse cases: not needed, because this changes CI metadata only"
TITLE = "ci(ci): scenario policy follow-up"


def _context(
    *sources: str, mode: str = "report-only", approved: bool = False
) -> ScenarioPolicyContext:
    return ScenarioPolicyContext(
        repository="Jianyu010/PPMA",
        issue_labels={42: {"type/feature"}},
        protected_sources=sources,
        maintainer_approved=approved,
        mode=mode,
    )


@pytest.mark.parametrize("source", ["Closes #42", "Fixes #42", "Resolves #42"])
def test_feature_close_from_title_warns_without_case(tmp_path: Path, source: str) -> None:
    result = check(TITLE, BODY, [], tmp_path, scenario_context=_context(source))
    assert not result.errors
    assert any("Closing feature" in warning for warning in result.warnings)


def test_feature_close_from_commit_enforces_when_policy_enabled(tmp_path: Path) -> None:
    result = check(
        TITLE, BODY, [], tmp_path, scenario_context=_context("Closes #42", mode="enforce")
    )
    assert any("Closing feature" in error for error in result.errors)


def test_feature_close_from_commit_accepts_current_head_approval(tmp_path: Path) -> None:
    result = check(
        TITLE, BODY, [], tmp_path, scenario_context=_context("Closes #42", approved=True)
    )
    assert not result.errors
    assert not result.warnings


def test_part_of_in_title_or_commit_does_not_close_feature(tmp_path: Path) -> None:
    result = check(
        TITLE, BODY, [], tmp_path, scenario_context=_context("Part of #42", mode="enforce")
    )
    assert not result.errors
    assert not result.warnings


@pytest.mark.parametrize(
    "reason",
    [
        "<reason> and extra words",
        "<concrete reason> explained later",
        "TODO needs justification",
        "TBD once tests exist",
    ],
)
def test_placeholder_with_suffix_is_not_a_waiver(reason: str) -> None:
    action, problem = use_case_declaration("Use cases: not needed, because " + reason)
    assert action is None
    assert problem is not None


def test_local_title_reservoir_close_is_always_hard_error(tmp_path: Path) -> None:
    result = check("ci(ci): Fixes #1370", BODY, [], tmp_path)
    assert any("must never be closed" in error for error in result.errors)


def test_commit_reservoir_close_is_always_hard_error(tmp_path: Path) -> None:
    result = check(
        TITLE, BODY, [], tmp_path, scenario_context=_context("Resolves #1370")
    )
    assert any("must never be closed" in error for error in result.errors)


class _ReadOnlyApi:
    """No-network fake for the exact PR snapshot/commit/label path."""

    repo = "Jianyu010/PPMA"

    def __init__(self, message: str) -> None:
        self.message = message
        self.pr = {
            "title": TITLE,
            "body": BODY,
            "head": {"sha": "head"},
            "base": {"ref": "main", "sha": "base"},
            "changed_files": 0,
            "commits": 1,
        }
        self.issues_read: list[str] = []

    def json(self, path: str) -> Any:
        if path == "/pulls/7":
            return self.pr
        if path == "/issues/42":
            self.issues_read.append(path)
            return {"labels": [{"name": "type/feature"}]}
        if path == "/issues/1370":
            return {"labels": [{"name": "type/test"}]}
        raise AssertionError(f"unexpected API read: {path}")

    def pages(self, path: str) -> list[Any]:
        if path == "/pulls/7/files":
            return []
        if path == "/pulls/7/commits":
            return [{"commit": {"message": self.message}}]
        if path == "/pulls/7/reviews":
            return []
        raise AssertionError(f"unexpected API page read: {path}")


def test_api_reads_labels_for_commit_only_feature_close(
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = _ReadOnlyApi("Closes #42")
    assert ci_api.hygiene(api, 7) == 0
    assert api.issues_read == ["/issues/42"]
    assert "Closing feature" in capsys.readouterr().out


def test_api_rejects_reservoir_close_from_commit() -> None:
    api = _ReadOnlyApi("Fixes #1370")
    assert ci_api.hygiene(api, 7) == 1


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("report-only", 0), ("enforce", 1)],
)
def test_local_from_gh_cannot_certify_missing_api_evidence(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    expected: int,
) -> None:
    from scripts import ci_hygiene

    monkeypatch.setattr(ci_hygiene, "_from_gh", lambda: (TITLE, BODY, "origin/main"))
    monkeypatch.setattr(ci_hygiene, "changed_files", lambda _base: [])
    monkeypatch.setattr(ci_hygiene, "SCENARIO_POLICY_MODE", mode)
    assert ci_hygiene.main(["--from-gh"]) == expected
    output = capsys.readouterr().out
    assert "lacks complete commit, issue-label and approval metadata" in output
