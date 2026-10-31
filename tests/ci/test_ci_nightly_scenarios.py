"""#2095: the inputs the night hands its impact selection never narrow it by accident."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_nightly_scenarios as preparer
from scripts.ci_api import ApiError


class FakeReader:
    """Answers the two endpoints by path, and records every read."""

    def __init__(
        self,
        *,
        runs: list[dict[str, Any]] | None = None,
        files: list[str] | None = None,
        fail: Exception | None = None,
        status: str = "ahead",
    ) -> None:
        self.runs = runs if runs is not None else []
        self.files = files if files is not None else []
        self.fail = fail
        self.status = status
        self.paths: list[str] = []

    def json(self, path: str) -> Any:
        self.paths.append(path)
        if self.fail is not None:
            raise self.fail
        if path.startswith("/actions/workflows/"):
            return {"workflow_runs": self.runs}
        return {
            "status": self.status,
            "files": [{"filename": name} for name in self.files],
        }


def _run(sha: str) -> dict[str, Any]:
    return {"head_sha": sha}


def _stub(monkeypatch: pytest.MonkeyPatch, reader: FakeReader) -> None:
    """Answer main's real ``ci_api.Api`` construction with the fake."""

    class Stub:
        def __init__(self, token: str, repo: str, base: str = "") -> None:
            self.reader = reader

        def json(self, path: str) -> Any:
            return reader.json(path)

    monkeypatch.setattr(preparer, "Api", Stub)


def test_the_base_is_the_newest_green_night_before_the_candidate() -> None:
    gh = FakeReader(runs=[_run("ccc"), _run("bbb"), _run("aaa")], files=["src/ppma/x.py"])
    result = preparer.prepare(gh, candidate="ccc", workflow="nightly.yml")
    assert result["last_green_sha"] == "bbb"
    assert result["changed_paths"] == ["src/ppma/x.py"]
    assert result["state"] == "OK"


def test_a_candidate_that_is_itself_green_never_compares_with_itself() -> None:
    # A re-run of the night sees its own head as the newest green run; the base is the one before.
    gh = FakeReader(runs=[_run("ccc"), _run("bbb")], files=["docs/a.md"])
    assert preparer.prepare(gh, candidate="ccc")["last_green_sha"] == "bbb"


def test_no_green_night_before_the_candidate_keeps_the_protected_core() -> None:
    gh = FakeReader(runs=[_run("ccc")])
    result = preparer.prepare(gh, candidate="ccc")
    assert result["state"] == "FAIL_OPEN"
    assert result["last_green_sha"] is None
    assert result["changed_paths"] == []
    assert "no green Nightly" in result["reason"]
    assert not any("/compare/" in path for path in gh.paths)


def test_a_short_list_is_the_whole_diff_and_is_deduplicated() -> None:
    gh = FakeReader(runs=[_run("bbb")], files=["a.py", "b.py", "a.py"])
    assert preparer.prepare(gh, candidate="ccc")["changed_paths"] == ["a.py", "b.py"]


def test_a_full_list_is_a_truncated_diff_and_fails_open() -> None:
    # The compare's `files` is one list capped at 300, not a paginated one: a full list may be
    # missing every file after it, so it is never read as the whole diff.
    gh = FakeReader(runs=[_run("bbb")], files=[f"f{i}.py" for i in range(preparer.FILES_CAP)])
    result = preparer.prepare(gh, candidate="ccc")
    assert result["state"] == "FAIL_OPEN"
    assert result["changed_paths"] == []
    assert result["last_green_sha"] == "bbb"
    assert "cap" in result["reason"]
    assert len([path for path in gh.paths if "/compare/" in path]) == 1


@pytest.mark.parametrize("status", ["behind", "diverged", ""])
def test_a_compare_the_candidate_is_not_ahead_of_fails_open(status: str) -> None:
    # `behind` means the base is newer than the candidate: its file list is the merge-base diff,
    # and an empty one would narrow the night to the protected core by accident.
    gh = FakeReader(runs=[_run("bbb")], files=[], status=status)
    result = preparer.prepare(gh, candidate="ccc")
    assert result["state"] == "FAIL_OPEN"
    assert result["changed_paths"] == []
    assert "no change" in result["reason"]


def test_an_identical_compare_is_no_change_and_stays_green() -> None:
    gh = FakeReader(runs=[_run("bbb")], files=[], status="identical")
    result = preparer.prepare(gh, candidate="ccc")
    assert result["state"] == "OK"
    assert result["changed_paths"] == []


@pytest.mark.parametrize(
    "failure",
    [ApiError("reset"), ValueError("bad json"), TypeError("odd body")],
)
def test_a_failed_read_is_fail_open_not_a_red_night(failure: Exception) -> None:
    result = preparer.prepare(FakeReader(fail=failure), candidate="ccc")
    assert result["state"] == "FAIL_OPEN"
    assert result["changed_paths"] == []
    assert result["last_green_sha"] is None
    assert "could not read the diff" in result["reason"]


def test_main_writes_both_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = tmp_path / "changed.txt"
    sha = tmp_path / "last-green.txt"
    _stub(monkeypatch, FakeReader(runs=[_run("bbb")], files=["a.py", "b/c.py"]))
    code = preparer.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--candidate-sha",
            "ccc",
            "--changed-paths-out",
            str(paths),
            "--last-green-out",
            str(sha),
        ]
    )
    assert code == 0
    assert paths.read_text(encoding="utf-8") == "a.py\nb/c.py\n"
    assert sha.read_text(encoding="utf-8") == "bbb\n"


def test_main_leaves_empty_inputs_so_no_stale_diff_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = tmp_path / "changed.txt"
    sha = tmp_path / "last-green.txt"
    paths.write_text("old.py\n", encoding="utf-8")
    sha.write_text("aaa\n", encoding="utf-8")
    _stub(monkeypatch, FakeReader(fail=ApiError("down")))
    code = preparer.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--candidate-sha",
            "ccc",
            "--changed-paths-out",
            str(paths),
            "--last-green-out",
            str(sha),
        ]
    )
    assert code == 0
    assert paths.read_text(encoding="utf-8") == ""
    assert sha.read_text(encoding="utf-8") == "\n"


def test_missing_identity_is_a_usage_error_not_a_silent_fail_open(tmp_path: Path) -> None:
    # Explicit empties: the CI runner's own GITHUB_REPOSITORY/GITHUB_TOKEN/GITHUB_SHA would
    # otherwise supply an identity and turn this into a network call.
    code = preparer.main(
        [
            "--repo",
            "",
            "--token",
            "",
            "--candidate-sha",
            "",
            "--changed-paths-out",
            str(tmp_path / "changed.txt"),
        ]
    )
    assert code == 2
    assert not (tmp_path / "changed.txt").exists()


def test_the_summary_names_the_base_and_the_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub(monkeypatch, FakeReader(runs=[_run("bbb")], files=["a.py"]))
    preparer.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--candidate-sha",
            "ccc",
            "--changed-paths-out",
            str(tmp_path / "changed.txt"),
        ]
    )
    printed = json.loads(capsys.readouterr().out)
    assert printed["state"] == "OK"
    assert printed["reason"] == "1 changed paths since bbb"


def test_the_report_summary_names_the_selection_and_each_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "scenario-execution.json"
    report.write_text(
        json.dumps(
            {
                "selection": {
                    "mode": "impact",
                    "reason": "1 selected, 0 shadow, 2 omitted",
                    "selected": ["a/one"],
                    "shadow": [],
                },
                "reserved_call_ceiling": 8,
                "reason": "ran",
                "lane": "nightly.yml/scenarios-live",
                "tier": "nightly",
                "cases": [{"scenario_id": "a", "case_id": "one", "state": "PASS"}],
            }
        ),
        encoding="utf-8",
    )
    assert preparer.main(["--summarize-report", str(report)]) == 0
    printed = capsys.readouterr().out
    # #2215: the summary says which lane ran this selection, not only which tier it selected.
    assert "lane: nightly.yml/scenarios-live — tier nightly" in printed
    assert "selection: impact — 1 selected, 0 shadow, 2 omitted" in printed
    assert "selected: a/one" in printed
    assert "reserved calls: 8; reason: ran" in printed
    assert "  a/one: PASS" in printed


def test_a_report_without_a_lane_says_unknown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#2215: an older receipt that predates `--lane` is never given a tier's name instead."""
    report = tmp_path / "scenario-execution.json"
    report.write_text(json.dumps({"cases": []}), encoding="utf-8")
    assert preparer.main(["--summarize-report", str(report)]) == 0
    assert "lane: unknown — tier unknown" in capsys.readouterr().out


def test_an_unreadable_report_is_a_warning_line_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "scenario-execution.json"
    report.write_text("[1, 2]", encoding="utf-8")
    assert preparer.main(["--summarize-report", str(report)]) == 1
    assert "report is not an object" in capsys.readouterr().err
    assert preparer.main(["--summarize-report", str(tmp_path / "missing.json")]) == 1
