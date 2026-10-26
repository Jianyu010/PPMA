"""Strict zero-network tests for the authenticated one-command metric report."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import sys
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.ci_regression_evidence import authenticated_report, main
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
