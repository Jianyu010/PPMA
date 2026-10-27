"""Validate the SHA-bound, report-only bilingual GUI browser artifact (#1293).

This is an offline deterministic check, not a release gate. It must work with
Python assertions disabled and reject missing, stale, or synthetic PASS evidence.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_EXPECTED = {
    ("en", "normal"): "PASS",
    ("en", "broken-route"): "FAIL",
    ("zh", "normal"): "PASS",
    ("zh", "broken-route"): "FAIL",
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate(path: Path, head_sha: str, expected_case: Path | None = None) -> None:
    """Fail closed unless all four exact-SHA browser results are present and valid."""
    _require(len(head_sha) == 40, "missing or invalid GITHUB_SHA")
    report: Any = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(report, dict), "report is not an object")
    _require(report.get("head_sha") == head_sha, "stale or unbound report")
    expected_digest: str | None = None
    expected_ledger: list[dict[str, str]] | None = None
    if expected_case is not None:
        _require(expected_case.is_file(), "expected GUI case is missing")
        # The workflow invokes this file as a script; its directory, not the repo root,
        # is sys.path[0]. Import the canonical schema from the checked-out root.
        root = str(Path(__file__).resolve().parents[2])
        if root not in sys.path:
            sys.path.insert(0, root)
        from tests.scenarios.schema import Case, _read_yaml

        # Revalidate the checked-in case itself: the report's `case` field is not proof.
        selected_case = Case.model_validate(_read_yaml(expected_case)).model_dump(
            mode="json", exclude_none=True
        )
        expected_digest = hashlib.sha256(
            json.dumps(
                selected_case, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()
        expected_ledger = [
            item["ledger"] for item in selected_case["predicates"] if "ledger" in item
        ]
        _require(bool(expected_ledger), "expected GUI case has no ledger predicate")
        selected = report.get("case")
        _require(
            isinstance(selected, str) and Path(selected).resolve() == expected_case.resolve(),
            "GUI report case mismatch",
        )
    _require(report.get("status") == "PASS", "GUI browser proof failed")
    _require(
        report.get("report_only") is True and report.get("release_evidence") is False,
        "report-only evidence flags invalid",
    )
    checks = report.get("checks")
    _require(isinstance(checks, list) and len(checks) == 4, "expected four GUI checks")
    seen: set[tuple[str, str]] = set()
    for row in checks:
        _require(isinstance(row, dict), "invalid GUI check")
        language = row.get("language")
        mode = row.get("mode")
        _require(isinstance(language, str) and isinstance(mode, str), "invalid GUI case key")
        key = (language, mode)
        _require(key in _EXPECTED and key not in seen, "duplicate or unexpected GUI case")
        seen.add(key)
        expected = _EXPECTED[key]
        _require(row.get("expect") == expected, "incorrect expected GUI outcome")
        _require(row.get("observed") == expected, "incorrect observed GUI outcome")
        _require(row.get("verified") is True, "unverified GUI case")
        raw_result = row.get("result")
        _require(isinstance(raw_result, str), "missing GUI result path")
        result_path = Path(raw_result)
        expected_path = path.parent / language / mode / "result.json"
        # Compare resolved paths: the workflow passes a relative report path while a
        # producer may record resolved result paths (#1461 F6).
        _require(
            result_path.resolve() == expected_path.resolve(),
            "unexpected GUI result path",
        )
        _require(
            result_path.resolve().is_relative_to(path.parent.resolve()),
            "GUI result escapes report directory",
        )
        evidence: Any = json.loads(result_path.read_text(encoding="utf-8"))
        _require(isinstance(evidence, dict), "GUI result is not an object")
        if expected_digest is not None:
            _require(
                evidence.get("case_sha256") == expected_digest,
                "GUI result case digest mismatch",
            )
            _require(
                evidence.get("case_ledger") == expected_ledger,
                "GUI result case ledger mismatch",
            )
        _require(evidence.get("language") == language, "GUI result language mismatch")
        _require(evidence.get("status") == expected, "GUI result status mismatch")
        if mode == "broken-route":
            hits = evidence.get("denied_request_count")
            _require(
                isinstance(hits, int) and not isinstance(hits, bool) and hits > 0,
                "broken route was not intercepted",
            )
            # An intercepted route is not a negative proof by itself: the structured failure
            # must be one of the selected case's declared ledger predicates, short of its
            # bound, and the rendered error must name that exact predicate (#1461 F5).
            failure = evidence.get("failure")
            _require(
                isinstance(failure, dict) and failure.get("kind") == "ledger",
                "broken-route failure was not a ledger predicate",
            )
            predicate = failure.get("predicate")
            _require(
                isinstance(predicate, dict) and set(predicate) == {"kind", "type", "count"},
                "broken-route failure lacks a structured ledger predicate",
            )
            _require(
                all(isinstance(predicate[key], str) for key in ("kind", "type", "count")),
                "broken-route ledger predicate fields must be strings",
            )
            declared = evidence.get("case_ledger")
            _require(
                isinstance(declared, list) and predicate in declared,
                "broken-route predicate is not the selected case's ledger predicate",
            )
            minimum = re.fullmatch(r">=(\d+)", predicate["count"])
            bound = int(minimum.group(1)) if minimum is not None else -1
            found = failure.get("found")
            _require(
                isinstance(found, int) and not isinstance(found, bool) and 0 <= found < bound,
                "broken-route ledger predicate was satisfied",
            )
            rendered = (
                f"ledger {predicate['kind']}/{predicate['type']}: "
                f"expected {predicate['count']}, found {found}"
            )
            error = evidence.get("error")
            _require(
                isinstance(error, str) and rendered in error,
                "broken-route error does not name the failed ledger predicate",
            )
        else:
            cursor = evidence.get("ledger_after")
            _require(
                isinstance(cursor, int) and not isinstance(cursor, bool) and cursor >= 0,
                "normal GUI result lacks a valid ledger cursor",
            )
    _require(seen == set(_EXPECTED), "incomplete GUI language/mode matrix")


def main(argv: list[str] | None = None) -> int:
    """Return nonzero on any missing, invalid or unbound evidence."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (1, 2):
        print("usage: validate_gui_report.py REPORT_JSON [EXPECTED_CASE_YAML]", file=sys.stderr)
        return 2
    try:
        sha = os.environ.get("GITHUB_SHA", "")
        validate(Path(args[0]), sha, Path(args[1]) if len(args) == 2 else None)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"GUI_REPORT_ONLY_FAIL: {exc}", file=sys.stderr)
        return 1
    print("GUI_REPORT_ONLY_PASS:", sha)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
