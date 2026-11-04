"""Fail-closed verifier for Nightly's zero-call fake GUI scenario artifacts (#1293).

The scenario runner stores each receipt under a versioned per-run, per-attempt
root. Never infer the path from a case name or adopt a stale sibling attempt.
This is advisory browser observation, not release/promotion evidence.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_REQUIRED = {
    ("gui-controls", "web-request-box"),
    ("gui-controls", "settings-controls"),
    ("gui-controls", "save-test-reload-request-answer"),
}
_ROOT = re.compile(r"cases/v2/[0-9]{8}T[0-9]{6}Z-[0-9]+-[a-f0-9]{8}\Z")
_ATTEMPT = re.compile(r"attempt-[0-9]{4}\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")


class EvidenceError(ValueError):
    """A missing, mismatched or unsafe GUI observation."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as error:
        raise EvidenceError(f"unreadable GUI evidence: {path.name}") from error
    if not isinstance(result, dict):
        raise EvidenceError("GUI evidence must be an object")
    return result


def verify(root: Path, candidate_sha: str) -> None:
    """Validate the required bilingual GUI cases from the runner's own recorded attempt paths."""
    if not isinstance(candidate_sha, str) or not _SHA.fullmatch(candidate_sha):
        raise EvidenceError("invalid candidate SHA")
    report = _read_json(root / "scenario-execution.json")
    cases = report.get("cases")
    if (
        report.get("candidate_sha") != candidate_sha
        or report.get("backend") != "fake"
        or report.get("observed_calls_used") != 0
        or report.get("observed_calls_complete") is not True
        or not isinstance(cases, list)
        or type(report.get("selected_cases")) is not int
        or len(cases) != report["selected_cases"]
    ):
        raise EvidenceError("fake GUI scenario receipt is incomplete or mismatched")

    evidence_root = report.get("evidence_root")
    if (
        report.get("evidence_layout") != "v2"
        or not isinstance(evidence_root, str)
        or not _ROOT.fullmatch(evidence_root)
    ):
        raise EvidenceError("missing or unsafe versioned evidence root")

    expected = {}
    for case in cases:
        if not isinstance(case, dict):
            raise EvidenceError("invalid case receipt")
        scenario_id, case_id = case.get("scenario_id"), case.get("case_id")
        if (
            not isinstance(scenario_id, str)
            or not isinstance(case_id, str)
            or not re.fullmatch(r"[a-z0-9-]+", scenario_id)
            or not re.fullmatch(r"[a-z0-9-]+", case_id)
        ):
            raise EvidenceError("invalid case identity")
        key = (scenario_id, case_id)
        if (
            key in expected
            or case.get("state") != "OBSERVED_PASS"
            or type(case.get("calls_used")) is not int
            or case["calls_used"] != 0
        ):
            raise EvidenceError("duplicate, failed, or paid GUI case")
        rel = case.get("evidence_path")
        if not isinstance(rel, str) or not rel.startswith(evidence_root + "/"):
            raise EvidenceError("attempt path does not match this run")
        attempt = rel.removeprefix(evidence_root + "/")
        if not _ATTEMPT.fullmatch(attempt):
            raise EvidenceError("attempt path does not name one isolated attempt")
        location = (root / rel).resolve()
        if not location.is_relative_to(root.resolve()):
            raise EvidenceError("attempt path escapes the evidence root")
        expected[key] = location

    if not _REQUIRED.issubset(expected):
        raise EvidenceError("required GUI cases missing from observed attempts")
    for scenario, case_id in sorted(_REQUIRED):
        for language in ("en", "zh"):
            source = expected[(scenario, case_id)] / scenario / case_id / language / "result.json"
            observed = _read_json(source)
            if observed.get("status") != "PASS" or observed.get("language") != language:
                raise EvidenceError(f"fake GUI case/language did not pass: {case_id}/{language}")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m tests.scenarios.gui_evidence ROOT", file=sys.stderr)
        return 2
    try:
        verify(Path(sys.argv[1]), os.environ.get("CANDIDATE_SHA", ""))
    except EvidenceError as error:
        print(f"GUI_SCENARIO_BLOCKED: {error}", file=sys.stderr)
        return 1
    print(
        "GUI_SCENARIO_OBSERVED_ONLY: exact SHA, all required cases, both languages, "
        "zero model calls"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
