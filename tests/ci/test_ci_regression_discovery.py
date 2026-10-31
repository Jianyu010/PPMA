"""Zero-network evidence discovery tests; synthetic Actions rows are never E2E proof."""

from __future__ import annotations

import json
import socket
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_regression_evidence import discover_prior_run_ids, main
from scripts.ci_regression_metrics import MetricsError

SHA = "a" * 40
WORKFLOW = ".github/workflows/nightly.yml"


class FakeDiscovery:
    def __init__(self, total: int = 8, candidate: int = 6, *, workflow: str = WORKFLOW) -> None:
        self.candidate = candidate
        self.workflow = workflow
        self.runs: dict[int, dict[str, Any]] = {}
        self.artifacts: dict[int, list[dict[str, Any]]] = {}
        start = datetime(2026, 10, 1, tzinfo=UTC)
        for number in range(1, total + 1):
            self.runs[number] = {
                "id": number,
                "head_sha": SHA,
                "head_branch": "main",
                "path": workflow,
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "created_at": (start + timedelta(minutes=number)).isoformat(),
            }
            self.artifacts[number] = [
                {
                    "name": f"regression-metrics-{number}-1",
                    "expired": False,
                }
            ]
        self.listing = sorted(self.runs, reverse=True)

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET"
        number = int(path.removeprefix("/actions/runs/"))
        assert path == f"/actions/runs/{number}"
        return deepcopy(self.runs[number])

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        if key == "workflow_runs":
            lane = self.workflow.removeprefix(".github/workflows/")
            assert path == f"/actions/workflows/{lane}/runs?branch=main&status=success"
            assert limit == 1
            return [deepcopy(self.runs[number]) for number in self.listing]
        assert key == "artifacts"
        assert limit == 2
        number = int(path.split("/")[3])
        name = f"regression-metrics-{number}-{self.runs[number]['run_attempt']}"
        assert path == f"/actions/runs/{number}/artifacts?name={name}"
        # Model GitHub's server-side exact-name filter, even if the metric
        # artifact would occur after hundreds of unrelated artifacts.
        return [deepcopy(item) for item in self.artifacts[number] if item.get("name") == name]


def _discover(gh: FakeDiscovery) -> tuple[list[int], dict[str, Any]]:
    return discover_prior_run_ids(gh, candidate_run_id=gh.candidate, candidate_sha=SHA)


def test_discovery_uses_unexpired_actions_metadata_without_creation_cutoff() -> None:
    gh = FakeDiscovery()
    gh.artifacts[3] = []
    gh.artifacts[4][0]["expired"] = True
    gh.runs[2]["path"] = ".github/workflows/other.yml"
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        ids, details = _discover(gh)
    assert ids == [8, 7, 5, 1]
    assert details["newer_or_tied_creation"] == 2
    assert details["missing_artifact"] == 1
    assert details["expired_artifact"] == 1
    assert details["selected_prior_runs"] == 4
    assert details["scan_window_limited"] is False
    assert details["mode"].startswith("bounded Actions metadata")


@pytest.mark.parametrize("mutation", ["sha", "path", "attempt", "timestamp"])
def test_discovery_rejects_untrusted_candidate(mutation: str) -> None:
    gh = FakeDiscovery()
    if mutation == "sha":
        gh.runs[6]["head_sha"] = "b" * 40
    elif mutation == "path":
        gh.runs[6]["path"] = "other.yml"
    elif mutation == "attempt":
        gh.runs[6]["run_attempt"] = True
    else:
        gh.runs[6]["created_at"] = "not-a-timestamp"
    with pytest.raises(MetricsError):
        _discover(gh)


def test_discovery_rejects_duplicate_run_ids() -> None:
    gh = FakeDiscovery()
    gh.listing.append(gh.listing[0])
    with pytest.raises(MetricsError, match="duplicate"):
        _discover(gh)


@pytest.mark.parametrize("mutation", ["ambiguous", "unknown_expiry", "bad_attempt"])
def test_discovery_does_not_silently_ignore_ambiguous_evidence(mutation: str) -> None:
    gh = FakeDiscovery()
    if mutation == "ambiguous":
        gh.artifacts[5].append(deepcopy(gh.artifacts[5][0]))
    elif mutation == "unknown_expiry":
        gh.artifacts[5][0].pop("expired")
    else:
        gh.runs[5]["run_attempt"] = 0
    with pytest.raises(MetricsError):
        _discover(gh)


def test_discovery_caps_sources_and_marks_incomplete_search_window() -> None:
    gh = FakeDiscovery(total=100, candidate=100)
    ids, details = _discover(gh)
    assert len(ids) == 64
    assert ids[0] == 99
    assert ids[-1] == 36
    assert details["scan_window_limited"] is True
    assert details["source_cap_limited"] is True


def test_discovery_with_no_artifacts_is_not_a_green_baseline() -> None:
    gh = FakeDiscovery()
    for number in gh.artifacts:
        gh.artifacts[number] = []
    ids, details = _discover(gh)
    assert ids == []
    assert details["selected_prior_runs"] == 0
    assert details["missing_artifact"] == 7


def test_discovery_finds_named_metric_after_many_unrelated_artifacts() -> None:
    gh = FakeDiscovery()
    metric = gh.artifacts[5][0]
    gh.artifacts[5] = [{"name": f"unrelated-{index}", "expired": False} for index in range(250)] + [
        metric
    ]
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        ids, details = _discover(gh)
    assert 5 in ids
    assert details["missing_artifact"] == 0


def test_discovery_refuses_unfiltered_artifact_response() -> None:
    gh = FakeDiscovery()
    original = gh.pages

    def unfiltered(path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        if key == "artifacts":
            return [{"name": "unrelated", "expired": False}]
        return original(path, key=key, limit=limit)

    with (
        patch.object(gh, "pages", side_effect=unfiltered),
        pytest.raises(MetricsError, match="unfiltered"),
    ):
        _discover(gh)


def test_candidate_rerun_keeps_later_created_potential_history() -> None:
    gh = FakeDiscovery(candidate=3)
    # The candidate's Actions created_at remains the original attempt's time,
    # but a rerun may complete after runs 4-8. Only case finished_at in the
    # authenticated comparator can determine which are actual predecessors.
    gh.runs[3]["run_attempt"] = 2
    gh.runs[4]["created_at"] = gh.runs[3]["created_at"]
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        ids, details = _discover(gh)
    assert ids == [8, 7, 6, 5, 4, 2, 1]
    assert details["newer_or_tied_creation"] == 5


def test_discovery_finds_the_weekly_observation_lane_when_named() -> None:
    weekly = ".github/workflows/cadence-evidence.yml"
    gh = FakeDiscovery(workflow=weekly)
    with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        ids, details = discover_prior_run_ids(
            gh, candidate_run_id=gh.candidate, candidate_sha=SHA, workflow=weekly
        )
    assert gh.candidate not in ids
    assert ids == [8, 7, 5, 4, 3, 2, 1]
    assert details["selected_prior_runs"] == 7
    assert details["workflow"] == weekly


def test_a_lane_is_never_silently_substituted_for_another() -> None:
    # A Weekly run is not a Nightly candidate, even when it is complete and green.
    gh = FakeDiscovery(workflow=".github/workflows/cadence-evidence.yml")
    with pytest.raises(MetricsError, match="trusted main metric lane"):
        _discover(gh)


def test_an_unlisted_workflow_path_is_refused_before_any_request() -> None:
    gh = FakeDiscovery()
    with (
        patch.object(gh, "call", side_effect=AssertionError("no request")),
        pytest.raises(MetricsError, match="invalid candidate identity"),
    ):
        discover_prior_run_ids(
            gh,
            candidate_run_id=6,
            candidate_sha=SHA,
            workflow=".github/workflows/pull_request.yml",
        )


def test_cli_discovery_passes_selected_ids_to_authenticated_collector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    gh = FakeDiscovery()
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-not-a-real-token")
    output = tmp_path / "report.json"
    report = {"state": "NO_BASELINE", "evidence": {"state": "AUTHENTICATED_ACTIONS"}}
    with (
        patch("scripts.ci_gate.GitHub", return_value=gh),
        patch(
            "scripts.ci_regression_evidence.authenticated_report",
            return_value=report,
        ) as collector,
        patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
    ):
        assert (
            main(
                [
                    "--candidate-run-id",
                    "6",
                    "--candidate-sha",
                    SHA,
                    "--discover-prior",
                    "--case",
                    "core-confidence/respond-once",
                    "--out",
                    str(output),
                ]
            )
            == 0
        )
    assert collector.call_args.kwargs["prior_run_ids"] == [8, 7, 5, 4, 3, 2, 1]
    saved = json.loads(output.read_text())
    assert saved["state"] == "NO_BASELINE"
    assert saved["evidence"]["discovery"]["selected_prior_runs"] == 7
    assert "PRIVATE" not in capsys.readouterr().out


def test_cli_refuses_mixing_discovery_with_manual_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-not-a-real-token")
    out = tmp_path / "report.json"
    with (
        patch("scripts.ci_gate.GitHub"),
        pytest.raises(SystemExit) as error,
    ):
        main(
            [
                "--candidate-run-id",
                "6",
                "--candidate-sha",
                SHA,
                "--discover-prior",
                "--prior-run-id",
                "5",
                "--case",
                "core-confidence/respond-once",
                "--out",
                str(out),
            ]
        )
    assert error.value.code == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")
    assert not out.exists()
