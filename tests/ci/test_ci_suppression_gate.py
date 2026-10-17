"""Negative mutation tests for audited security suppressions."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_suppression_gate import PRODUCTION_ROOTS, scan


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Create a minimal isolated package for each mutation."""
    path = tmp_path / "src" / "example.py"
    path.parent.mkdir()
    path.write_text("answer = 42\n", encoding="utf-8")
    return path


def test_clean_file_and_explicit_rule_ids_pass(source: Path, tmp_path: Path) -> None:
    source.write_text(
        'comment = "# nosec"\nanswer = 42  # nosec B310, B602\n',
        encoding="utf-8",
    )
    assert scan(tmp_path, ("src",)) == []


@pytest.mark.parametrize(
    "comment",
    ["# nosec", "# NOSEC", "# nosec because I said so", "# nosec B", "# nosec B310; nosec"],
)
def test_blanket_suppressions_fail(source: Path, tmp_path: Path, comment: str) -> None:
    source.write_text(f"answer = 42  {comment}\n", encoding="utf-8")
    assert "nosec needs explicit B-rule" in scan(tmp_path, ("src",))[0]


def test_code_strings_are_not_security_suppressions(source: Path, tmp_path: Path) -> None:
    source.write_text('message = "# nosec in a string"\n', encoding="utf-8")
    assert scan(tmp_path, ("src",)) == []


def test_missing_sources_and_unreadable_files_fail(tmp_path: Path, source: Path) -> None:
    assert "missing source directory" in scan(tmp_path, ("missing",))[0]
    source.write_bytes(b"\xff\xfe\xff")
    assert "cannot inspect comments" in scan(tmp_path, ("src",))[0]


def test_every_production_component_is_scanned(tmp_path: Path) -> None:
    for root in PRODUCTION_ROOTS:
        path = tmp_path / root / "example.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("value = 1\n", encoding="utf-8")
    assert scan(tmp_path) == []
    target = tmp_path / PRODUCTION_ROOTS[-1] / "example.py"
    target.write_text("value = 1  # nosec\n", encoding="utf-8")
    assert "connectors/eventkit" in scan(tmp_path)[0]
