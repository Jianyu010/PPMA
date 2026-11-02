"""The Stage-B executor may only declare a ceiling its release row allows (#1284)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_route_budget import DEFAULT_SECONDS, route_ceiling

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs/specs/release-matrix-v2.json"


def _manifest(tmp_path: Path, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps({"rows": rows}), encoding="utf-8")
    return path


def _row(route: str | None, seconds: Any) -> dict[str, Any]:
    evidence: dict[str, Any] = {"kind": "e2e-receipt"}
    if route is not None:
        evidence["route"] = route
    return {"id": "row", "timeout_seconds": seconds, "evidence": evidence}


def test_the_committed_manifest_bounds_each_route_it_names() -> None:
    # #1284: a flat 9000 fit neither Linux row, so every real receipt was BLOCKED by the matrix.
    assert route_ceiling(MANIFEST, "synthetic-soak") == 2700
    assert route_ceiling(MANIFEST, "offline-check") == 3600


def test_the_tightest_row_naming_the_route_wins(tmp_path: Path) -> None:
    path = _manifest(tmp_path, [_row("synthetic-soak", 2700), _row("synthetic-soak", 1800)])
    assert route_ceiling(path, "synthetic-soak") == 1800


def test_a_route_no_row_names_keeps_the_coordinator_default(tmp_path: Path) -> None:
    # The row is what makes a route provable; before one exists the run stays as bounded as the
    # coordinator's own default rather than being refused for an invented one.
    path = _manifest(tmp_path, [_row("offline-check", 3600), _row(None, 60)])
    assert route_ceiling(path, "synthetic-soak") == DEFAULT_SECONDS


def test_a_bound_that_is_not_a_positive_integer_is_refused(tmp_path: Path) -> None:
    # ``True`` is an ``int`` subclass in Python, so ``isinstance`` alone would let a JSON ``true``
    # through as a one-second ceiling (review F4).
    for seconds in (0, -1, True, "2700", 2700.0, None):
        with pytest.raises(SystemExit):
            route_ceiling(_manifest(tmp_path, [_row("synthetic-soak", seconds)]), "synthetic-soak")


def test_a_row_that_names_the_route_without_a_bound_is_refused(tmp_path: Path) -> None:
    row = {"id": "row", "evidence": {"kind": "e2e-receipt", "route": "synthetic-soak"}}
    with pytest.raises(SystemExit):
        route_ceiling(_manifest(tmp_path, [row]), "synthetic-soak")


def test_a_manifest_the_matrix_would_refuse_is_never_read_as_a_bound(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({}), encoding="utf-8")
    with pytest.raises(KeyError):
        route_ceiling(path, "synthetic-soak")


def test_the_cli_prints_the_bound_the_workflow_passes_on(tmp_path: Path) -> None:
    path = _manifest(tmp_path, [_row("synthetic-soak", 2700)])
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/ci_route_budget.py"),
            "--manifest",
            str(path),
            "--route",
            "synthetic-soak",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout == "2700\n"
