"""Run locked Bandit on every production distribution; scanner errors also fail closed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SOURCES = ("src", "contracts/src", "conformance/src")


def scan(root: Path) -> int:
    """Block medium/high findings, incomplete scans and unavailable scanners."""
    for source in SOURCES:
        if not (root / source).is_dir() or not any((root / source).rglob("*.py")):
            print(f"SECURITY_GATE_FAILED: missing Python sources: {source}")
            return 1
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "bandit",
                "-q",
                "-r",
                *SOURCES,
                "-ll",
                "-f",
                "json",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        report = json.loads(result.stdout)
        if not isinstance(report, dict) or not isinstance(report.get("errors"), list):
            raise ValueError("invalid Bandit report")
        if not isinstance(report.get("results"), list) or not report.get("metrics"):
            raise ValueError("incomplete Bandit report")
    except (OSError, ValueError) as exc:
        print(f"SECURITY_GATE_FAILED: scanner unavailable or invalid report: {exc}")
        return 1
    for finding in report["results"]:
        print(
            f"{finding['filename']}:{finding['line_number']} "
            f"{finding['test_id']}: {finding['issue_text']}"
        )
    for error in report["errors"]:
        print(f"SECURITY_GATE_FAILED: scan error: {error}")
    if result.returncode or report["results"] or report["errors"]:
        print(f"SECURITY_GATE_FAILED: Bandit exit {result.returncode}")
        return 1
    print(
        "SECURITY_GATE_PASS: all production packages, medium/high severity, all confidence levels"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(scan(Path(__file__).resolve().parents[1]))
