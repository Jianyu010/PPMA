"""Zero-network negative cases for #1292 PR metadata / HEAD race protection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_api
from scripts.ci_api import ApiError, hygiene


class RacingApi:
    """API returns two PR snapshots, with a possible intervening update."""

    repo = "Jianyu010/PPMA"

    def __init__(
        self,
        *,
        second_head: str = "abc",
        second_body: str = "Closes #42",
        second_base: str = "baseabc",
        second_title: str = "ci(hygiene): policy",
        reported_files: int | None = 1,
        listed_files: int = 1,
        second_reported_files: int | None = None,
    ) -> None:
        self.calls = 0
        self.second_head = second_head
        self.second_body = second_body
        self.second_base = second_base
        self.second_title = second_title
        self.reported_files = reported_files
        self.listed_files = listed_files
        self.second_reported_files = second_reported_files

    def json(self, path: str) -> dict[str, Any]:
        if path == "/pulls/99":
            self.calls += 1
            return {
                "title": "ci(hygiene): policy" if self.calls == 1 else self.second_title,
                "changed_files": (
                    self.reported_files
                    if self.calls == 1 or self.second_reported_files is None
                    else self.second_reported_files
                ),
                "body": "Closes #42" if self.calls == 1 else self.second_body,
                "commits": 0,
                "head": {"sha": "abc" if self.calls == 1 else self.second_head},
                "base": {"ref": "main", "sha": "baseabc" if self.calls == 1 else self.second_base},
            }
        if path == "/issues/42":
            return {"labels": [{"name": "type/feature"}]}
        raise AssertionError(path)

    def pages(self, path: str) -> list[dict[str, Any]]:
        if path == "/pulls/99/commits":
            return []
        if path == "/pulls/99/files":
            return [
                {"filename": f"src/ppma/example{i}.py", "status": "modified"}
                for i in range(self.listed_files)
            ]
        raise AssertionError(path)


def test_workflow_event_head_mismatch_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="differs from the workflow event"):
        hygiene(RacingApi(), 99, expected_head_sha="old")


def test_head_change_during_api_reads_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="metadata changed during validation"):
        hygiene(RacingApi(second_head="new"), 99)


def test_body_change_during_api_reads_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="metadata changed during validation"):
        hygiene(RacingApi(second_body="Closes #1370"), 99)


def test_stable_snapshot_is_report_only(capsys: Any) -> None:
    assert hygiene(RacingApi(), 99, expected_head_sha="abc") == 0
    assert "scenario policy (report-only)" in capsys.readouterr().out


def test_workflow_event_base_mismatch_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="base differs from the workflow event"):
        hygiene(RacingApi(), 99, expected_head_sha="abc", expected_base_sha="old")


def test_workflow_event_target_mismatch_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="target differs from the workflow event"):
        hygiene(RacingApi(), 99, expected_head_sha="abc", expected_base_ref="other")


def test_base_move_without_head_move_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="metadata changed during validation"):
        hygiene(RacingApi(second_base="newbase"), 99)


def test_title_edit_without_head_move_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="metadata changed during validation"):
        hygiene(RacingApi(second_title="ci(hygiene): changed"), 99)


def test_stable_event_head_and_base_pass(capsys: Any) -> None:
    assert (
        hygiene(
            RacingApi(),
            99,
            expected_head_sha="abc",
            expected_base_sha="baseabc",
            expected_base_ref="main",
        )
        == 0
    )
    assert "scenario policy (report-only)" in capsys.readouterr().out


def test_truncated_pr_file_list_is_hard_failure() -> None:
    # GitHub caps the files endpoint at 3,000; simulate a truncated page set.
    with pytest.raises(ApiError, match="changed-file list incomplete"):
        hygiene(RacingApi(reported_files=3001, listed_files=3000), 99)


def test_missing_file_count_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="changed-file list incomplete"):
        hygiene(RacingApi(reported_files=None), 99)


def test_file_count_changes_during_metadata_read_is_hard_failure() -> None:
    with pytest.raises(ApiError, match="metadata changed during validation"):
        hygiene(RacingApi(second_reported_files=2), 99)


def test_consistent_multi_file_list_passes(capsys: Any) -> None:
    assert hygiene(RacingApi(reported_files=2, listed_files=2), 99) == 0
    assert "scenario policy (report-only)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("event_number", "base_sha", "expected"),
    [
        (99, "baseabc", 0),
        (99, "stale-base", 1),
        (98, "baseabc", 1),
        (99, "", 1),
    ],
)
def test_cli_binds_pr_head_and_base_from_workflow_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event_number: int,
    base_sha: str,
    expected: int,
) -> None:
    event = {
        "number": event_number,
        "pull_request": {
            "head": {"sha": "abc"},
            "base": {"sha": base_sha, "ref": "main"},
        },
    }
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GH_TOKEN", "fake-offline")
    monkeypatch.setenv("GITHUB_REPOSITORY", "Jianyu010/PPMA")
    monkeypatch.setattr(ci_api, "Api", lambda *_args: RacingApi())
    assert ci_api.main(["hygiene", "--pr", "99"]) == expected
