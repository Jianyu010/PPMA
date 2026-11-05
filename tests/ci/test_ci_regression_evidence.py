"""Strict zero-network tests for the authenticated one-command metric report."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import sys
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.ci_regression_evidence import (
    _provenance_markdown,
    _write_new,
    authenticated_report,
    main,
)
from scripts.ci_regression_measurement import (
    export_history_archive,
    restore_history_archive,
)
from scripts.ci_regression_metrics import MetricsError, _envelope, _identity, extract

SHA = "a" * 40
HASH = "b" * 64
CASE = "core-confidence/respond-once"


def _run(number: int) -> dict[str, Any]:
    """An explicitly synthetic fixture, never a real Nightly observation."""
    return {
        "schema_version": 1,
        "run_id": f"actions-{number}-1",
        "sha": SHA,
        "started_at": f"2026-10-{number:02}T10:00:00Z",
        "finished_at": f"2026-10-{number:02}T11:00:00Z",
        "platform": "linux",
        "backend": "fake",
        "agent": "fake",
        "model": "synthetic-model",
        "judge": {"model": None, "rubric_version": None},
        "environment": {
            "id": "synthetic-linux",
            "os_version": "linux-test",
            "architecture": "x86_64",
            "runner_class": "fake-runner",
        },
        "cost_model": None,
        "verdict": "PASS",
        "private_prompt": "PRIVATE_NEVER_PUBLISH",
        "scenarios": [
            {
                "id": "core-confidence",
                "verdict": "PASS",
                "cases": [
                    {
                        "id": "respond-once",
                        "case_hash": HASH,
                        "status": "active",
                        "verdict": "PASS",
                        "attempts": [
                            {
                                "repeat": repeat,
                                "verdict": "PASS",
                                "metrics": {
                                    "model_calls": 1,
                                    "input_tokens": 100,
                                    "output_tokens": 20,
                                    "wall_seconds": 1.5,
                                },
                            }
                            for repeat in (1, 2, 3)
                        ],
                    }
                ],
            }
        ],
    }


class FakeActions:
    """Fake authenticated GitHub API and artifact downloads, no socket use."""

    def __init__(self, numbers: range) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.artifacts: dict[int, dict[str, Any]] = {}
        self.archives: dict[int, bytes] = {}
        for number in numbers:
            record = extract(_run(number), SHA)[0]
            name = f"records/{_identity(record)}.json"
            archive_buffer = io.BytesIO()
            with zipfile.ZipFile(archive_buffer, "w") as zipped:
                zipped.writestr(name, json.dumps(_envelope(record)))
            archive = archive_buffer.getvalue()
            self.archives[500 + number] = archive
            self.runs[number] = {
                "id": number,
                "head_sha": SHA,
                "head_branch": "main",
                "path": ".github/workflows/nightly.yml",
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
            self.artifacts[number] = {
                "id": 500 + number,
                "name": f"regression-metrics-{number}-1",
                "expired": False,
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "workflow_run": {
                    "id": number,
                    "head_sha": SHA,
                    "head_branch": "main",
                },
            }

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET"
        if path == f"/compare/{SHA}...main?per_page=1":
            return {"status": "ahead"}
        number = int(path.removeprefix("/actions/runs/"))
        assert path == f"/actions/runs/{number}"
        return deepcopy(self.runs[number])

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        assert key == "artifacts"
        assert limit == 100
        number = int(path.split("/")[3])
        assert path == f"/actions/runs/{number}/artifacts"
        return [deepcopy(self.artifacts[number])]

    def download(self, artifact_id: int) -> bytes:
        return self.archives[artifact_id]


def _compare(gh: FakeActions, prior: list[int]) -> dict[str, Any]:
    return authenticated_report(
        gh,
        gh.download,
        candidate_run_id=6,
        candidate_sha=SHA,
        prior_run_ids=prior,
        case_id=CASE,
    )


def test_six_authenticated_artifacts_make_one_advisory_five_run_baseline() -> None:
    gh = FakeActions(range(1, 7))
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        report = _compare(gh, [1, 2, 3, 4, 5])
    assert report["state"] == "ADVISORY"
    assert report["baseline_count"] == 5
    assert report["metrics"]["input_tokens"]["baseline"]["median"] == 100
    assert report["evidence"]["state"] == "AUTHENTICATED_ACTIONS"
    assert report["evidence"]["source_count"] == 6
    assert report["evidence"]["sources"][-1]["actions_run_id"] == 6
    assert "PRIVATE_NEVER_PUBLISH" not in json.dumps(report)


def test_authenticated_report_preserves_the_verified_lane_in_json_and_markdown() -> None:
    weekly = ".github/workflows/cadence-evidence.yml"
    gh = FakeActions(range(1, 7))
    for run in gh.runs.values():
        run["path"] = weekly
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        report = authenticated_report(
            gh,
            gh.download,
            candidate_run_id=6,
            candidate_sha=SHA,
            prior_run_ids=[1, 2, 3, 4, 5],
            case_id=CASE,
            workflow=weekly,
        )
    assert report["state"] == "ADVISORY"
    assert report["evidence"]["workflow"] == weekly
    assert {source["workflow"] for source in report["evidence"]["sources"]} == {weekly}
    assert _provenance_markdown(report).count(f"`{weekly}`") == 6
    # Even a fully valid Weekly source cannot be silently presented as Nightly.
    with pytest.raises(MetricsError, match="trusted main workflow"):
        _compare(gh, [1, 2, 3, 4, 5])


def test_four_or_duplicate_history_runs_cannot_create_a_baseline() -> None:
    gh = FakeActions(range(1, 7))
    for prior in ([1, 2, 3, 4], [1, 1, 2, 3, 4]):
        report = _compare(gh, prior)
        assert report["state"] == "NO_BASELINE"
        assert report["baseline_count"] == 4
        assert report["evidence"]["source_count"] == 5


@pytest.mark.parametrize("mutation", ["expired", "sha", "attempt", "wrong_id"])
def test_untrusted_or_stale_actions_source_is_blocked(mutation: str) -> None:
    gh = FakeActions(range(1, 7))
    if mutation == "expired":
        gh.artifacts[2]["expired"] = True
    elif mutation == "sha":
        gh.runs[2]["head_sha"] = "c" * 40
    elif mutation == "attempt":
        gh.runs[2]["run_attempt"] = 2
    else:
        gh.runs[2]["id"] = 100
    with pytest.raises(MetricsError):
        _compare(gh, [1, 2, 3, 4, 5])


def test_invalid_ids_and_candidate_reuse_refuse_before_download() -> None:
    gh = FakeActions(range(1, 7))
    for previous in ([1, 6], [0], cast(list[int], [True]), list(range(1, 66))):
        with pytest.raises(MetricsError):
            _compare(gh, previous)


def test_no_candidate_case_cannot_be_called_green() -> None:
    gh = FakeActions(range(1, 7))
    with pytest.raises(MetricsError, match="unique eligible case"):
        authenticated_report(
            gh,
            gh.download,
            candidate_run_id=6,
            candidate_sha=SHA,
            prior_run_ids=[1, 2, 3, 4, 5],
            case_id="other-case/missing",
        )


def test_cli_without_credentials_is_bounded_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ci_regression_evidence.py",
            "--candidate-run-id",
            "6",
            "--candidate-sha",
            SHA,
            "--case",
            CASE,
            "--out",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")
    assert not output.exists()


def test_provenance_marks_only_the_five_selected_prior_actions_runs() -> None:
    gh = FakeActions(range(1, 9))
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        report = authenticated_report(
            gh,
            gh.download,
            candidate_run_id=8,
            candidate_sha=SHA,
            prior_run_ids=[1, 2, 3, 4, 5, 6, 7],
            case_id=CASE,
        )
    sources = report["evidence"]["sources"]
    assert report["baseline_count"] == 5
    selected_ids = [source["actions_run_id"] for source in sources if source["baseline_rank"]]
    assert selected_ids == [3, 4, 5, 6, 7]
    ranks = [source["baseline_rank"] for source in sources]
    assert ranks == [None, None, 5, 4, 3, 2, 1, None]
    assert all(source["case_comparable"] for source in sources[:-1])
    assert sources[-1]["role"] == "CANDIDATE"
    assert sources[-1]["baseline_rank"] is None
    assert all(source["case_finished_at"] for source in sources)
    markdown = _provenance_markdown(report)
    assert "### Authenticated Actions provenance" in markdown
    assert "ZIP SHA-256" in markdown
    assert f"`{sources[2]['artifact_sha256']}`" in markdown
    assert "3/1" in markdown
    assert "8/1" in markdown


def test_noncomparable_source_is_visible_but_never_selected_as_baseline() -> None:
    gh = FakeActions(range(1, 8))
    altered = _run(2)
    altered["model"] = "different-synthetic-model"
    record = extract(altered, SHA)[0]
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w") as zipped:
        zipped.writestr(f"records/{_identity(record)}.json", json.dumps(_envelope(record)))
    archive = archive_buffer.getvalue()
    gh.archives[502] = archive
    gh.artifacts[2]["digest"] = "sha256:" + hashlib.sha256(archive).hexdigest()
    report = _compare(gh, [1, 2, 3, 4, 5])
    assert report["state"] == "NO_BASELINE"
    assert report["baseline_count"] == 4
    source = report["evidence"]["sources"][1]
    assert source["case_comparable"] is False
    assert source["baseline_rank"] is None
    assert source["role"] == "NOT_SELECTED"


def test_cli_serialization_failure_leaves_no_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    report = {"invalid_float": float("inf")}
    with (
        patch("scripts.ci_gate.GitHub"),
        patch("scripts.ci_regression_evidence.authenticated_report", return_value=report),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--case",
                CASE,
                "--out",
                str(tmp_path / "report.json"),
            ]
        )
    assert error.value.code == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")
    assert not (tmp_path / "report.json").exists()


def test_cli_second_output_failure_rolls_back_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    report = _compare(FakeActions(range(1, 7)), [1, 2, 3, 4, 5])
    calls = 0

    def fail_second(path: Path, content: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise PermissionError("injected write failure")
        _write_new(path, content)

    with (
        patch("scripts.ci_gate.GitHub"),
        patch("scripts.ci_regression_evidence.authenticated_report", return_value=report),
        patch("scripts.ci_regression_evidence._write_new", side_effect=fail_second),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--case",
                CASE,
                "--out",
                str(tmp_path / "report.json"),
                "--markdown-out",
                str(tmp_path / "report.md"),
            ]
        )
    assert error.value.code == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")
    assert not (tmp_path / "report.json").exists()
    assert not (tmp_path / "report.md").exists()


def test_atomic_report_cleanup_failure_keeps_complete_published_output(
    tmp_path: Path, capsys: Any
) -> None:
    """A linked report stays READY; persistent cleanup failure is redacted and visible."""
    out = tmp_path / "report.json"
    payload = b'{"state":"ADVISORY"}\n'
    with patch(
        "scripts.ci_regression_evidence.os.unlink",
        side_effect=PermissionError("synthetic staging cleanup failure"),
    ) as unlink:
        _write_new(out, payload)
    assert unlink.call_count == 2
    assert out.read_bytes() == payload
    warning = capsys.readouterr().err
    assert warning.count("WARNING: private metric staging cleanup failed") == 1
    assert str(tmp_path) not in warning
    assert "synthetic staging cleanup failure" not in warning


def test_atomic_report_cleanup_retries_transient_unlink(tmp_path: Path, capsys: Any) -> None:
    """A transient staging cleanup failure is retried without leaking a temp file."""
    out = tmp_path / "report.json"
    real_unlink = os.unlink
    attempts = 0

    def transient_unlink(path: str) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("synthetic transient cleanup failure")
        real_unlink(path)

    with (
        patch("scripts.ci_regression_evidence.os.unlink", side_effect=transient_unlink),
        patch("scripts.ci_regression_evidence.time.sleep") as wait,
    ):
        _write_new(out, b"complete")
    assert attempts == 2
    wait.assert_called_once_with(0.05)
    assert out.read_bytes() == b"complete"
    assert not list(tmp_path.glob(".authenticated-metrics-*"))
    assert capsys.readouterr().err == ""


def test_atomic_report_collision_preserves_original_error_after_cleanup_failure(
    tmp_path: Path, capsys: Any
) -> None:
    """An existing report must not be overwritten or hidden by a cleanup error."""
    out = tmp_path / "report.json"
    out.write_bytes(b"original")
    with (
        patch(
            "scripts.ci_regression_evidence.os.unlink",
            side_effect=PermissionError("synthetic staging cleanup failure"),
        ) as unlink,
        pytest.raises(FileExistsError),
    ):
        _write_new(out, b"replacement")
    assert unlink.call_count == 2
    assert out.read_bytes() == b"original"
    warning = capsys.readouterr().err
    assert "WARNING: private metric staging cleanup failed" in warning
    assert str(tmp_path) not in warning
    assert "synthetic staging cleanup failure" not in warning


@pytest.mark.parametrize(
    "warning_error", [BrokenPipeError("closed stderr"), ValueError("closed stream")]
)
@pytest.mark.parametrize("destination_exists", [False, True])
def test_cleanup_warning_failure_never_masks_publication(
    tmp_path: Path, warning_error: Exception, destination_exists: bool
) -> None:
    """Even a broken warning stream cannot change publication or collision outcomes."""
    out = tmp_path / "report.json"
    if destination_exists:
        out.write_bytes(b"original")
    with (
        patch(
            "scripts.ci_regression_evidence.os.unlink",
            side_effect=PermissionError("private staging failure"),
        ),
        patch("scripts.ci_regression_evidence.time.sleep"),
        patch("builtins.print", side_effect=warning_error) as warning,
    ):
        if destination_exists:
            with pytest.raises(FileExistsError):
                _write_new(out, b"replacement")
        else:
            _write_new(out, b"complete")
    warning.assert_called_once()
    assert out.read_bytes() == (b"original" if destination_exists else b"complete")


def test_cli_broken_stdout_preserves_complete_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_regression_evidence import main

    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    report = _compare(FakeActions(range(1, 7)), [1, 2, 3, 4, 5])
    with (
        patch("scripts.ci_gate.GitHub"),
        patch("scripts.ci_regression_evidence.authenticated_report", return_value=report),
        patch("builtins.print", side_effect=BrokenPipeError("closed stdout")),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--case",
                CASE,
                "--out",
                str(tmp_path / "report.json"),
                "--markdown-out",
                str(tmp_path / "report.md"),
            ]
        )
    assert error.value.code == 2
    saved = json.loads((tmp_path / "report.json").read_text())
    markdown = (tmp_path / "report.md").read_text()
    assert saved["evidence"]["state"] == "AUTHENTICATED_ACTIONS"
    assert saved["baseline_count"] == 5
    assert "Authenticated Actions provenance" in markdown
    assert "PRIVATE_NEVER_PUBLISH" not in markdown


def test_cli_broken_stdout_without_files_stays_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stdout-only caller gets exit 2, not an uncaught traceback."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    report = _compare(FakeActions(range(1, 7)), [1, 2, 3, 4, 5])
    with (
        patch("scripts.ci_gate.GitHub"),
        patch("scripts.ci_regression_evidence.authenticated_report", return_value=report),
        patch("builtins.print", side_effect=BrokenPipeError("closed stdout")),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--case",
                CASE,
            ]
        )
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure_mode", ["buffered_flush", "closed_stream"])
def test_cli_redirected_stdout_fails_with_exit_two_before_interpreter_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
) -> None:
    """A buffered pipe error must not escape only during interpreter shutdown."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    report = _compare(FakeActions(range(1, 7)), [1, 2, 3, 4, 5])

    class BufferedBrokenPipe(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError("buffered reader closed")

    stdout: io.StringIO = (
        BufferedBrokenPipe() if failure_mode == "buffered_flush" else io.StringIO()
    )
    if failure_mode == "closed_stream":
        stdout.close()

    out = tmp_path / "report.json"
    md = tmp_path / "report.md"
    with (
        patch("scripts.ci_gate.GitHub"),
        patch("scripts.ci_regression_evidence.authenticated_report", return_value=report),
        patch.object(sys, "stdout", stdout),
        patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--case",
                CASE,
                "--out",
                str(out),
                "--markdown-out",
                str(md),
            ]
        )
    assert error.value.code == 2
    assert json.loads(out.read_text())["baseline_count"] == 5
    assert "Authenticated Actions provenance" in md.read_text()
    if failure_mode == "buffered_flush":
        assert stdout.getvalue().endswith("\n")


def _expired_run(number: int) -> dict[str, Any]:
    """A synthetic run whose September timestamps predate every fresh source."""
    run = _run(number)
    run["run_id"] = f"actions-{number}-1"
    run["started_at"] = f"2026-09-{number:02}T10:00:00Z"
    run["finished_at"] = f"2026-09-{number:02}T11:00:00Z"
    return run


def _lane_archive(tmp_path: Path, numbers: range) -> Path:
    """A durable archive of an authenticated-lane history, as a second runner sees it."""
    from scripts.ci_regression_metrics import ingest

    history = tmp_path / "lane-history"
    for number in numbers:
        run_file = tmp_path / f"expired-{number}.json"
        run_file.write_text(json.dumps(_expired_run(number)))
        ingest(history, run_file, SHA)
    (history / ".actions-workflow.json").write_text(
        json.dumps({"workflow": ".github/workflows/nightly.yml"}), encoding="utf-8"
    )
    archive = tmp_path / "durable-archive"
    export_history_archive(history, archive)
    restored = tmp_path / "restored-history"
    restore_history_archive(archive, restored)
    return restored


def test_restored_archive_seeds_expired_history_never_as_authenticated(tmp_path: Path) -> None:
    """#2052: retention-expired cohorts re-enter only as ARCHIVE_VERIFIED."""
    gh = FakeActions(range(1, 7))
    restored = _lane_archive(tmp_path, range(7, 12))
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        without = _compare(gh, [1, 2])
        report = authenticated_report(
            gh,
            gh.download,
            candidate_run_id=6,
            candidate_sha=SHA,
            prior_run_ids=[1, 2],
            case_id=CASE,
            restored_history=restored,
        )
    assert without["state"] == "NO_BASELINE"
    assert without["baseline_count"] == 2
    # The restored archive turns a two-source scan into a full five-run view.
    assert report["state"] == "ADVISORY"
    assert report["baseline_count"] == 5
    assert report["evidence"]["restored_records"] == 5
    assert report["evidence"]["restored_state"] == "ARCHIVE_VERIFIED"
    # Freshly collected sources stay AUTHENTICATED; the restore never claims it.
    assert {source["actions_run_id"] for source in report["evidence"]["sources"]} == {1, 2, 6}
    assert "PRIVATE_NEVER_PUBLISH" not in json.dumps(report)


def test_restored_archive_lane_mismatch_is_refused(tmp_path: Path) -> None:
    """A Weekly-lane archive can never seed a Nightly authenticated report."""
    weekly = ".github/workflows/cadence-evidence.yml"
    gh = FakeActions(range(1, 7))
    for run in gh.runs.values():
        run["path"] = weekly
    restored = _lane_archive(tmp_path, range(7, 12))
    with (
        patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        pytest.raises(MetricsError, match=r"unmarked metric history|workflow mismatch"),
    ):
        authenticated_report(
            gh,
            gh.download,
            candidate_run_id=6,
            candidate_sha=SHA,
            prior_run_ids=[1, 2],
            case_id=CASE,
            workflow=weekly,
            restored_history=restored,
        )


def test_restored_history_without_archive_receipt_is_refused(tmp_path: Path) -> None:
    """F12: a copied records tree is not ARCHIVE_VERIFIED without the receipt
    only restore_history_archive writes."""
    gh = FakeActions(range(1, 7))
    history = tmp_path / "lane-history"
    history.mkdir()
    record = extract(_run(9), SHA)[0]
    records_dir = history / "records"
    records_dir.mkdir()
    (records_dir / f"{_identity(record)}.json").write_text(json.dumps(_envelope(record)))
    (history / ".actions-workflow.json").write_text(
        json.dumps({"workflow": ".github/workflows/nightly.yml"}), encoding="utf-8"
    )
    with (
        patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        pytest.raises(MetricsError, match="no archive receipt"),
    ):
        authenticated_report(
            gh,
            gh.download,
            candidate_run_id=6,
            candidate_sha=SHA,
            prior_run_ids=[1, 2],
            case_id=CASE,
            restored_history=history,
        )


def test_seed_carries_reset_markers_references_and_bridges(tmp_path: Path) -> None:
    """F19: audited reset markers and reference state travel with the seed;
    compare() must see the same exclusions the archive recorded."""
    from scripts.ci_regression_metrics import ingest as history_ingest
    from scripts.ci_regression_metrics import reset as audited_reset

    history = tmp_path / "lane-history"
    run_file = tmp_path / "reset-run.json"
    run_file.write_text(json.dumps(_run(9)))
    history_ingest(history, run_file, SHA)
    record = extract(_run(9), SHA)[0]
    audited_reset(history, record, "runner image recalibrated", "maintainer-x")
    (history / ".actions-workflow.json").write_text(
        json.dumps({"workflow": ".github/workflows/nightly.yml"}), encoding="utf-8"
    )
    archive = tmp_path / "durable-archive"
    export_history_archive(history, archive)
    restored = tmp_path / "restored-history"
    restore_history_archive(archive, restored)
    seeded = tmp_path / "seeded"
    seeded.mkdir()
    from scripts.ci_regression_evidence import _seed_restored_history

    count = _seed_restored_history(restored, seeded)
    assert count == 1
    assert list((seeded / "resets").glob("*.json")), "reset markers must travel with the seed"
    assert (seeded / ".actions-workflow.json").exists()
