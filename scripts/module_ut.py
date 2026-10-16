"""Run an explicit isolated-test catalogue and enforce per-module coverage ratchets."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from scripts.quality_evidence import source_identity

ROOT = Path(__file__).resolve().parents[1]
POLICY = "ci/quality-modules.toml"
OUT = Path(".data/ci")


def load_modules(root: Path) -> list[dict[str, Any]]:
    """Require one owner for every Python source and an explicit unit-test catalogue."""
    policy = tomllib.loads((root / POLICY).read_text(encoding="utf-8"))
    modules: list[dict[str, Any]] = policy["modules"]
    names = [m["id"] for m in modules]
    if len(names) != len(set(names)) or not modules:
        raise ValueError("duplicate or empty module registry")
    for module in modules:
        for field in ("line_floor", "branch_floor"):
            value = module[field]
            if type(value) not in (int, float) or not 0 <= value <= 100:
                raise ValueError("invalid coverage floor")
        for test in module["tests"]:
            path = root / test
            if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"invalid unit test path: {test}")
    for source in source_files(root):
        owners = [m for m in modules if owns(m, source)]
        if len(owners) != 1:
            raise ValueError(f"source needs exactly one module owner: {source}")
    return modules


def source_files(root: Path) -> list[str]:
    """List every source once, independently of which tests import it."""
    return sorted(
        p.relative_to(root).as_posix()
        for folder in ("src", "contracts/src", "conformance/src", "scripts")
        for p in (root / folder).rglob("*.py")
    )


def owns(module: dict[str, Any], source: str) -> bool:
    """Match exact files or directory prefixes, subtracting explicit child modules."""
    return any(source == p or source.startswith(p + "/") for p in module["sources"]) and not any(
        source == p or source.startswith(p + "/") for p in module.get("exclude", [])
    )


def percent(hit: int, total: int) -> float | None:
    """Zero executable lines/branches are N/A, never invented as 100 percent."""
    return 100 * hit / total if total else None


def summarize(
    modules: list[dict[str, Any]], coverage: dict[str, Any], root: Path
) -> list[dict[str, Any]]:
    """Aggregate counts (not averages) and fail on absent or malformed source coverage."""
    files = coverage["files"]
    results = []
    sources = source_files(root)
    for module in modules:
        expected = [source for source in sources if owns(module, source)]
        if not expected:
            raise ValueError(f"empty source module: {module['id']}")
        totals = dict.fromkeys(
            ("covered_lines", "num_statements", "covered_branches", "num_branches"), 0
        )
        for source in expected:
            if source not in files:
                raise ValueError(f"unmeasured unit source: {source}")
            summary = files[source]["summary"]
            for key in totals:
                value = summary[key]
                if type(value) is not int or value < 0:
                    raise ValueError(f"invalid coverage count: {source}")
                totals[key] += value
        if any(
            totals[a] > totals[b]
            for a, b in (("covered_lines", "num_statements"), ("covered_branches", "num_branches"))
        ):
            raise ValueError("coverage hits exceed denominator")
        line = percent(totals["covered_lines"], totals["num_statements"])
        branch = percent(totals["covered_branches"], totals["num_branches"])
        passed = (line is None or line >= module["line_floor"]) and (
            branch is None or branch >= module["branch_floor"]
        )
        results.append(
            {
                "module": module["id"],
                **totals,
                "line_pct": line,
                "branch_pct": branch,
                "line_floor": module["line_floor"],
                "branch_floor": module["branch_floor"],
                "target_line": 90,
                "target_branch": 85,
                "ratchet_passed": passed,
                "target_met": (line is None or line >= 90) and (branch is None or branch >= 85),
                "test_files": module["tests"],
            }
        )
    return results


def main() -> int:
    """Erase old evidence, run selected UTs offline, record failures and enforce each floor."""
    output = ROOT / OUT
    output.mkdir(parents=True, exist_ok=True)
    receipt = output / "module-ut.json"
    report = output / "module-ut-coverage.json"
    for path in (receipt, report, output / "dashboard.html", output / "dashboard.md"):
        path.unlink(missing_ok=True)
    identity = source_identity()
    result: dict[str, Any] = {"schema": 1, "source": identity, "passed": False, "modules": []}
    try:
        modules = load_modules(ROOT)
        tests = sorted({test for module in modules for test in module["tests"]})
        command = [
            sys.executable,
            "-m",
            "pytest",
            *tests,
            "-m",
            "not live",
            "-q",
            "--tb=short",
            "--cov=ppma",
            "--cov=ppma_contracts",
            "--cov=ppma_conformance",
            "--cov=scripts",
            "--cov-branch",
            f"--cov-report=json:{report}",
            f"--cov-report=xml:{output / 'module-ut-coverage.xml'}",
            f"--junitxml={output / 'module-ut.xml'}",
        ]
        result["test_exit_code"] = subprocess.run(command, cwd=ROOT, check=False).returncode
        result["modules"] = summarize(modules, json.loads(report.read_text()), ROOT)
        if source_identity() != identity:
            raise ValueError("source changed while unit tests were running")
        result["passed"] = result["test_exit_code"] == 0 and all(
            m["ratchet_passed"] for m in result["modules"]
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["error"] = f"module UT evidence failed: {type(exc).__name__}"
    receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    for module in result["modules"]:
        print(module["module"], module["line_pct"], module["branch_pct"], module["ratchet_passed"])
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
