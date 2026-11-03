"""Offline negatives for Nightly fake GUI per-attempt evidence verification (#1293)."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.scenarios.gui_evidence import EvidenceError, verify

SHA = "a" * 40
RUN = "cases/v2/20261028T010203Z-1234-1a2b3c4d"
REQUIRED = ("web-request-box", "settings-controls", "save-test-reload-request-answer")


def fixture(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "scenario-runner"
    root.mkdir()
    cases = []
    for i, case_id in enumerate(REQUIRED, 1):
        relative = f"{RUN}/attempt-{i:04d}"
        for language in ("en", "zh"):
            output = root / relative / "gui-controls" / case_id / language / "result.json"
            output.parent.mkdir(parents=True)
            output.write_text(
                json.dumps({"status": "PASS", "language": language}), encoding="utf-8"
            )
        cases.append(
            {
                "scenario_id": "gui-controls",
                "case_id": case_id,
                "state": "OBSERVED_PASS",
                "calls_used": 0,
                "evidence_path": relative,
            }
        )
    report = {
        "candidate_sha": SHA,
        "backend": "fake",
        "observed_calls_used": 0,
        "observed_calls_complete": True,
        "selected_cases": len(cases),
        "evidence_layout": "v2",
        "evidence_root": RUN,
        "cases": cases,
    }
    write(root, report)
    return root, report


def write(root: Path, report: dict[str, Any]) -> None:
    (root / "scenario-execution.json").write_text(json.dumps(report), encoding="utf-8")


def test_reads_the_versioned_attempts_from_the_receipt(tmp_path: Path) -> None:
    root, _ = fixture(tmp_path)
    verify(root, SHA)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(candidate_sha="b" * 40),
        lambda r: r.update(observed_calls_used=1),
        lambda r: r.update(observed_calls_complete=False),
        lambda r: r.update(selected_cases=3),
        lambda r: r.update(evidence_layout="v1"),
        lambda r: r.update(evidence_root="../outside"),
        lambda r: r["cases"][0].update(state="BLOCKED"),
        lambda r: r["cases"][0].update(calls_used=1),
        lambda r: r["cases"][0].update(evidence_path="../old/attempt-0001"),
        lambda r: r["cases"][0].update(evidence_path=f"{RUN}/../attempt-0001"),
        lambda r: r["cases"][0].update(evidence_path=f"{RUN}/attempt-0001/fake"),
        lambda r: r["cases"][0].update(case_id="../../external"),
        lambda r: r["cases"][0].update(case_id="settings-controls"),
    ],
)
def test_rejects_stale_or_mismatched_case_evidence(
    tmp_path: Path, change: Callable[[dict[str, Any]], None]
) -> None:
    root, report = fixture(tmp_path)
    change(report)
    write(root, report)
    with pytest.raises(EvidenceError):
        verify(root, SHA)


def test_rejects_missing_or_wrong_language(tmp_path: Path) -> None:
    root, report = fixture(tmp_path)
    path = (
        root
        / report["cases"][0]["evidence_path"]
        / "gui-controls"
        / "web-request-box"
        / "zh"
        / "result.json"
    )
    path.write_text('{"status":"PASS","language":"en"}', encoding="utf-8")
    with pytest.raises(EvidenceError, match="language"):
        verify(root, SHA)


def test_rejects_missing_result_even_when_receipt_claims_pass(tmp_path: Path) -> None:
    root, report = fixture(tmp_path)
    path = (
        root
        / report["cases"][1]["evidence_path"]
        / "gui-controls"
        / "settings-controls"
        / "en"
        / "result.json"
    )
    path.unlink()
    with pytest.raises(EvidenceError, match="unreadable GUI evidence"):
        verify(root, SHA)


def test_rejects_attempt_symlink_to_old_evidence(tmp_path: Path) -> None:
    root, report = fixture(tmp_path)
    attempt = root / report["cases"][0]["evidence_path"]
    old = tmp_path / "previous-run"
    attempt.rename(old)
    attempt.symlink_to(old, target_is_directory=True)
    with pytest.raises(EvidenceError, match="escapes"):
        verify(root, SHA)


def test_old_unversioned_layout_cannot_be_adopted(tmp_path: Path) -> None:
    root, report = fixture(tmp_path)
    report["evidence_root"] = "cases/gui-controls"
    write(root, report)
    with pytest.raises(EvidenceError, match="versioned"):
        verify(root, SHA)
