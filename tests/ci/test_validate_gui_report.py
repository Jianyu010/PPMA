"""Offline negatives for the manual GUI report's exact-SHA evidence contract (#1293)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.ci.validate_gui_report import validate
from tests.scenarios.schema import Case, _read_yaml

_SHA = "a" * 40
_ROOT = Path(__file__).resolve().parents[2]
_PREDICATE = {"kind": "event", "type": "user.request", "count": ">=1"}


def _report(tmp_path: Path, case: Path | None = None) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "gui"
    root.mkdir()
    case_data = (
        Case.model_validate(_read_yaml(case)).model_dump(mode="json", exclude_none=True)
        if case is not None
        else None
    )
    digest = (
        hashlib.sha256(
            json.dumps(case_data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        if case_data is not None
        else None
    )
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
            if case_data is not None:
                evidence["case_sha256"] = digest
                evidence["case_ledger"] = [
                    item["ledger"] for item in case_data["predicates"] if "ledger" in item
                ]
            if mode == "broken-route":
                # The evidence lists every declared predicate; the failure names the one the
                # denied request left unmet (the seeded question never gets asked, #1293).
                evidence.setdefault("case_ledger", [_PREDICATE])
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
    """Relabeling a copied result cannot replace the case that actually ran."""
    selected = _ROOT / "tests/scenarios/gui-controls/cases/web-request-box/case.yaml"
    other = _ROOT / "tests/scenarios/gui-controls/cases/settings-controls/case.yaml"
    path, report = _report(tmp_path, selected)
    report["case"] = str(selected)
    path.write_text(json.dumps(report), encoding="utf-8")
    validate(path, _SHA, selected)
    with pytest.raises(ValueError, match="GUI report case mismatch"):
        validate(path, _SHA, other)
    # F2: a forged wrapper path is not enough: each browser result hashes its executed case.
    report["case"] = str(other)
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="GUI result case digest mismatch"):
        validate(path, _SHA, other)
    with pytest.raises(ValueError, match="GUI report case mismatch"):
        validate(path, _SHA, selected)
    with pytest.raises(ValueError, match="expected GUI case is missing"):
        validate(path, _SHA, tmp_path / "missing.yaml")


@pytest.mark.parametrize("defect", ["digest", "ledger"])
def test_case_binding_rejects_tampered_browser_evidence(tmp_path: Path, defect: str) -> None:
    """All four per-run records must agree with the strictly parsed case."""
    selected = _ROOT / "tests/scenarios/gui-controls/cases/web-request-box/case.yaml"
    path, report = _report(tmp_path, selected)
    report["case"] = str(selected)
    path.write_text(json.dumps(report), encoding="utf-8")
    result = Path(report["checks"][0]["result"])
    evidence = json.loads(result.read_text(encoding="utf-8"))
    if defect == "digest":
        evidence["case_sha256"] = "0" * 64
    else:
        evidence["case_ledger"] = [{"kind": "event", "type": "other", "count": ">=1"}]
    result.write_text(json.dumps(evidence), encoding="utf-8")
    with pytest.raises(ValueError, match=r"GUI result case (digest|ledger) mismatch"):
        validate(path, _SHA, selected)


def test_expected_case_must_be_strict_valid_manifest(tmp_path: Path) -> None:
    """A path to arbitrary YAML cannot certify a GUI case."""
    path, report = _report(tmp_path)
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("synthetic fixture", encoding="utf-8")
    report["case"] = str(invalid)
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="expected YAML mapping"):
        validate(path, _SHA, invalid)


def test_both_gui_seeds_submit_the_route_used_by_the_negative() -> None:
    """F1: deleting the request would invalidate the shared route-fault protocol.

    The submit need not end the case any more: the seeded question is answered after it
    (#1293), and only answering steps may follow — the denied route must stay the one the
    negative intercepts.
    """
    for name in ("web-request-box", "settings-controls"):
        case = _ROOT / f"tests/scenarios/gui-controls/cases/{name}/case.yaml"
        data = Case.model_validate(_read_yaml(case)).model_dump(mode="json", exclude_none=True)
        steps = data["steps"]
        submitted = next(
            (
                at
                for at in range(len(steps) - 2)
                if steps[at].get("gui", {}).get("action") == "fill"
                and steps[at].get("gui", {}).get("role") == "textbox"
                and steps[at + 1].get("gui", {}).get("action") == "click"
                and steps[at + 1].get("gui", {}).get("role") == "button"
                and steps[at + 1].get("gui", {}).get("name") == {"en": "Ask", "zh": "提交"}
                and steps[at + 2] == {"wait": "settled"}
            ),
            None,
        )
        assert submitted is not None, name
        for after in steps[submitted + 3 :]:
            if after == {"wait": "settled"}:
                continue
            assert set(after) == {"gui"}, after
            assert after["gui"]["action"] in {"expect", "click"}, after
            assert after["gui"]["name"] == "File it", after
        assert {"ledger": _PREDICATE} in data["predicates"]


def test_case_binding_survives_python_optimized_mode(tmp_path: Path) -> None:
    """Case swap remains a hard failure with -O and PYTHONOPTIMIZE."""
    selected = _ROOT / "tests/scenarios/gui-controls/cases/web-request-box/case.yaml"
    path, report = _report(tmp_path, selected)
    report["case"] = str(_ROOT / "tests/scenarios/gui-controls/cases/settings-controls/case.yaml")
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
