"""Offline negatives for the manual GUI report's exact-SHA evidence contract (#1293)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.ci.validate_gui_report import validate

_SHA = "a" * 40
_ROOT = Path(__file__).resolve().parents[2]
_PREDICATE = {"kind": "event", "type": "user.request", "count": ">=1"}


def _report(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "gui"
    root.mkdir()
    rows: list[dict[str, Any]] = []
    for language in ("en", "zh"):
        for mode in ("normal", "broken-route"):
            expected = "PASS" if mode == "normal" else "FAIL"
            result = root / language / mode / "result.json"
            result.parent.mkdir(parents=True)
            evidence: dict[str, Any] = {
                "language": language,
                "status": expected,
                "ledger_after": 0,
                "denied_request_count": 1,
            }
            if mode == "broken-route":
                evidence["case_ledger"] = [_PREDICATE]
                evidence["failure"] = {"kind": "ledger", "predicate": _PREDICATE, "found": 0}
                evidence["error"] = (
                    "GuiLedgerError: ledger event/user.request: expected >=1, found 0"
                )
            result.write_text(json.dumps(evidence), encoding="utf-8")
            rows.append(
                {
                    "language": language,
                    "mode": mode,
                    "expect": expected,
                    "observed": expected,
                    "verified": True,
                    "result": str(result),
                }
            )
    report: dict[str, Any] = {
        "head_sha": _SHA,
        "status": "PASS",
        "report_only": True,
        "release_evidence": False,
        "checks": rows,
    }
    path = root / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path, report


def test_complete_bilingual_report_is_valid(tmp_path: Path) -> None:
    """Both languages and both route modes are required."""
    path, _ = _report(tmp_path)
    validate(path, _SHA)


@pytest.mark.parametrize(
    "defect",
    [
        "wrong_sha",
        "wrong_status",
        "release_flag",
        "missing_case",
        "duplicate_case",
        "unverified",
        "wrong_expect",
        "wrong_observed",
        "wrong_result_path",
        "route_not_intercepted",
        "broken_without_ledger_error",
        "broken_unstructured_failure",
        "broken_not_case_predicate",
        "broken_predicate_satisfied",
        "broken_error_names_other_predicate",
        "invalid_ledger_cursor",
    ],
)
def test_invalid_gui_report_fails_closed(tmp_path: Path, defect: str) -> None:
    """A fabricated PASS or absent negative proof is never sufficient."""
    path, report = _report(tmp_path)
    checks = report["checks"]
    if defect == "wrong_sha":
        report["head_sha"] = "b" * 40
    elif defect == "wrong_status":
        report["status"] = "FAIL"
    elif defect == "release_flag":
        report["release_evidence"] = True
    elif defect == "missing_case":
        checks.pop()
    elif defect == "duplicate_case":
        checks[-1] = checks[0]
    elif defect == "unverified":
        checks[0]["verified"] = False
    elif defect == "wrong_expect":
        checks[0]["expect"] = "FAIL"
    elif defect == "wrong_observed":
        checks[0]["observed"] = "FAIL"
    elif defect == "wrong_result_path":
        checks[0]["result"] = str(tmp_path / "other.json")
    elif defect == "route_not_intercepted":
        broken = Path(checks[1]["result"])
        evidence = json.loads(broken.read_text(encoding="utf-8"))
        evidence["denied_request_count"] = 0
        broken.write_text(json.dumps(evidence), encoding="utf-8")
    elif defect in {
        "broken_without_ledger_error",
        "broken_unstructured_failure",
        "broken_not_case_predicate",
        "broken_predicate_satisfied",
        "broken_error_names_other_predicate",
    }:
        broken = Path(checks[1]["result"])
        evidence = json.loads(broken.read_text(encoding="utf-8"))
        if defect == "broken_without_ledger_error":
            # A crash after the route was intercepted is never the case's negative proof.
            evidence["error"] = "BrowserTypeError: target closed"
            evidence.pop("failure")
        elif defect == "broken_unstructured_failure":
            # Free text mentioning the ledger must not stand in for a structured predicate.
            evidence["error"] = "GuiCaseError: ledger read failed during settle"
            evidence.pop("failure")
        elif defect == "broken_not_case_predicate":
            other = {"kind": "event", "type": "user.message", "count": ">=1"}
            evidence["failure"] = {"kind": "ledger", "predicate": other, "found": 0}
            evidence["error"] = "GuiLedgerError: ledger event/user.message: expected >=1, found 0"
        elif defect == "broken_predicate_satisfied":
            evidence["failure"] = {"kind": "ledger", "predicate": _PREDICATE, "found": 1}
        elif defect == "broken_error_names_other_predicate":
            evidence["error"] = "GuiCaseError: ledger read failed"
        broken.write_text(json.dumps(evidence), encoding="utf-8")
    elif defect == "invalid_ledger_cursor":
        normal = Path(checks[0]["result"])
        evidence = json.loads(normal.read_text(encoding="utf-8"))
        evidence["ledger_after"] = -1
        normal.write_text(json.dumps(evidence), encoding="utf-8")
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match=r"GUI|report|broken"):
        validate(path, _SHA)


def test_relative_report_path_matches_absolute_result_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The workflow validates a relative report path; a producer may record absolute results."""
    path, report = _report(tmp_path)
    for row in report["checks"]:
        row["result"] = str(Path(row["result"]).resolve())
    path.write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    validate(Path("gui/report.json"), _SHA)


def test_python_optimized_mode_does_not_disable_report_validation(tmp_path: Path) -> None:
    """A stale SHA must fail even with -O and PYTHONOPTIMIZE=1."""
    path, report = _report(tmp_path)
    report["head_sha"] = "b" * 40
    path.write_text(json.dumps(report), encoding="utf-8")
    env = {**os.environ, "GITHUB_SHA": _SHA, "PYTHONOPTIMIZE": "1"}
    completed = subprocess.run(
        [sys.executable, "-O", "scripts/ci/validate_gui_report.py", str(path)],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 1
    assert "stale or unbound report" in completed.stderr
    assert "GUI_REPORT_ONLY_PASS" not in completed.stdout


def test_report_binds_to_requested_case_not_another_seed(tmp_path: Path) -> None:
    """Two valid bilingual reports cannot be swapped across GUI cases."""
    path, report = _report(tmp_path)
    selected = tmp_path / "web-request-box.yaml"
    other = tmp_path / "settings-controls.yaml"
    selected.write_text("synthetic fixture", encoding="utf-8")
    other.write_text("other synthetic fixture", encoding="utf-8")
    report["case"] = str(selected)
    path.write_text(json.dumps(report), encoding="utf-8")
    validate(path, _SHA, selected)
    with pytest.raises(ValueError, match="GUI report case mismatch"):
        validate(path, _SHA, other)
    report["case"] = str(other)
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="GUI report case mismatch"):
        validate(path, _SHA, selected)
    with pytest.raises(ValueError, match="expected GUI case is missing"):
        validate(path, _SHA, tmp_path / "missing.yaml")


def test_case_binding_survives_python_optimized_mode(tmp_path: Path) -> None:
    """Case swap remains a hard failure with -O and PYTHONOPTIMIZE."""
    path, report = _report(tmp_path)
    selected = tmp_path / "web-request-box.yaml"
    selected.write_text("synthetic fixture", encoding="utf-8")
    report["case"] = str(tmp_path / "different.yaml")
    path.write_text(json.dumps(report), encoding="utf-8")
    env = {**os.environ, "GITHUB_SHA": _SHA, "PYTHONOPTIMIZE": "1"}
    completed = subprocess.run(
        [
            sys.executable,
            "-O",
            "scripts/ci/validate_gui_report.py",
            str(path),
            str(selected),
        ],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 1
    assert "GUI report case mismatch" in completed.stderr
    assert "GUI_REPORT_ONLY_PASS" not in completed.stdout
