"""Fail on missing coverage, uncovered production files or line/branch budget regressions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def validate(report: dict[str, Any], root: Path) -> list[str]:
    """Validate real coverage.py counts against all configured production and gate sources."""
    files = report.get("files", {})
    if not isinstance(files, dict) or not files:
        return ["coverage report has no measured files"]
    measured = {Path(name).as_posix() for name in files}
    missing = [
        path.relative_to(root).as_posix()
        for source in ("src", "contracts/src", "scripts")
        for path in (root / source).rglob("*.py")
        if path.relative_to(root).as_posix() not in measured
    ]
    problems = [f"unmeasured source: {name}" for name in missing]
    totals = report.get("totals", {})
    for hit, total, threshold in (
        ("covered_lines", "num_statements", 0.90),
        ("covered_branches", "num_branches", 0.85),
    ):
        numerator, denominator = totals.get(hit, 0), totals.get(total, 0)
        if (
            not isinstance(numerator, int)
            or not isinstance(denominator, int)
            or denominator <= 0
            or not 0 <= numerator <= denominator
            or numerator / denominator < threshold
        ):
            problems.append(f"{hit}/{total} below {threshold:.0%}: {numerator}/{denominator}")
    return problems


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    try:
        errors = validate(json.loads((root / ".data/ci/coverage.json").read_text()), root)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        errors = [f"coverage evidence unavailable: {type(exc).__name__}"]
    for error in errors:
        print(f"COVERAGE_FAILED: {error}")
    raise SystemExit(bool(errors))
