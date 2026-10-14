"""Negative regression tests for executable CI controls and policy files."""

from __future__ import annotations

import shutil
from pathlib import Path

from scripts.ci_integrity_gate import validate

ROOT = Path(__file__).resolve().parents[2]


def _fixture(tmp_path: Path) -> Path:
    sources = (
        "ci/main-ruleset.json",
        ".github/rulesets/ppma-main.json",
        ".github/CODEOWNERS",
        ".github/workflows/ci.yml",
        ".github/workflows/hygiene.yml",
        ".github/workflows/anti-corruption-gate.yml",
    )
    for name in sources:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    return tmp_path


def _mutate(root: Path, relative: str, original: str, replacement: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert original in text
    path.write_text(text.replace(original, replacement, 1), encoding="utf-8")


def test_repo_ci_control_plane_has_valid_file_semantics() -> None:
    assert validate(ROOT) == []


def test_removed_executed_gate_is_detected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(
        root,
        ".github/workflows/anti-corruption-gate.yml",
        "uv run --locked python scripts/quality_gate.py",
        "echo quality gate skipped",
    )
    assert any("missing executed command" in message for message in validate(root))


def test_disabled_step_is_rejected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(
        root,
        ".github/workflows/anti-corruption-gate.yml",
        "      - name: Merge policy validation\n",
        "      - name: Merge policy validation\n        if: false\n",
    )
    assert any("conditional/disabled step" in message for message in validate(root))


def test_broadened_workflow_permissions_are_rejected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(
        root, ".github/workflows/anti-corruption-gate.yml",
        "permissions:\n  contents: read", "permissions: write-all"
    )
    assert any("read-only" in message for message in validate(root))


def test_workflow_job_rename_is_detected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(
        root, ".github/workflows/anti-corruption-gate.yml",
        "  anti-corruption-gate:", "  optional-gate:"
    )
    assert any("required job" in message for message in validate(root))


def test_missing_sensitive_owner_is_rejected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(root, ".github/CODEOWNERS", "/bridge/ @", "# /bridge/ @")
    assert any("CODEOWNERS missing owned path /bridge/" in error for error in validate(root))


def test_changed_ruleset_mirror_is_rejected(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    _mutate(
        root,
        ".github/rulesets/ppma-main.json",
        '"enforcement": "active"',
        '"enforcement": "evaluate"',
    )
    assert any("ruleset mirror" in error for error in validate(root))
