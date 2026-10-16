"""Negative tests for measurable offline quality budgets."""

import math
from pathlib import Path
from typing import Any

import pytest

from scripts.coverage_gate import validate
from scripts.performance_gate import percentile, run
from scripts.quality_evidence import source_identity


@pytest.mark.parametrize("values", [[], [-1], [math.nan], [math.inf]])
def test_invalid_latency_samples_fail(values: list[float]) -> None:
    with pytest.raises(ValueError, match=r"required|finite"):
        percentile(values, 0.95)


def test_percentiles_include_tail() -> None:
    assert percentile(list(range(1, 101)), 0.95) == 95


def test_receipt_identifies_actual_source() -> None:
    identity = source_identity()
    assert len(identity["sha"]) == 40
    assert len(identity["source_sha256"]) == 64
    assert isinstance(identity["worktree_dirty"], bool)


@pytest.mark.parametrize(("count", "budget"), [(0, 100), (20, 0), (20, math.inf)])
def test_invalid_performance_budget_fails(tmp_path: Path, count: int, budget: float) -> None:
    with pytest.raises(ValueError, match="required"):
        run(tmp_path / "report.json", count, budget)


def test_actual_api_benchmark_has_committed_events(tmp_path: Path) -> None:
    result = run(tmp_path / "report.json", count=20, p95_limit_ms=1000)
    assert result["samples"] == 20
    assert result["profile"] == "demo/builtin"


@pytest.fixture
def covered(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    source = tmp_path / "src/sample.py"
    source.parent.mkdir()
    source.write_text("value = 1\n")
    return {
        "files": {"src/sample.py": {}},
        "totals": {
            "covered_lines": 90,
            "num_statements": 100,
            "covered_branches": 85,
            "num_branches": 100,
        },
    }, tmp_path


def test_coverage_baseline_passes(covered: tuple[dict[str, Any], Path]) -> None:
    report, root = covered
    assert validate(report, root) == []


@pytest.mark.parametrize("mutation", ["missing", "empty", "lines", "branches", "zero", "invalid"])
def test_coverage_regressions_fail(
    covered: tuple[dict[str, Any], Path],
    mutation: str,
) -> None:
    report, root = covered
    if mutation == "missing":
        report["files"] = {"other.py": {}}
    elif mutation == "empty":
        report["files"] = {}
    else:
        key, value = {
            "lines": ("covered_lines", 89),
            "branches": ("covered_branches", 84),
            "zero": ("num_branches", 0),
            "invalid": ("covered_lines", "90"),
        }[mutation]
        report["totals"][key] = value
    assert validate(report, root)
