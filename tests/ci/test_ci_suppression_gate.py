"""Behavioral tests for the nosec guard and changing workspace membership."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_suppression_gate import production_roots, scan


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A small source file that can be mutated without touching the repository."""
    path = tmp_path / "src" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text("answer = 42\n", encoding="utf-8")
    return path


def test_explicit_rule_identifiers_pass(source: Path, tmp_path: Path) -> None:
    source.write_text("answer = 42  # nosec B310, B602\n", encoding="utf-8")
    assert scan(tmp_path, ("src",)) == []
    source.write_text("answer = 42  #nosec: B310\n", encoding="utf-8")
    assert scan(tmp_path, ("src",)) == []


@pytest.mark.parametrize(
    "comment",
    [
        "# nosec",
        "# NOSEC",
        "# nosec because I said so",
        "# nosec B",
        "# nosec B310 # nosec",
    ],
)
def test_blanket_suppressions_fail(source: Path, tmp_path: Path, comment: str) -> None:
    source.write_text(f"answer = 42  {comment}\n", encoding="utf-8")
    assert "nosec needs explicit B-rule" in scan(tmp_path, ("src",))[0]


def test_prose_mentions_and_strings_are_not_bandit_directives(source: Path, tmp_path: Path) -> None:
    source.write_text(
        "# Please do not use the word nosec to silence security reports.\n"
        'message = "# nosec"\n'
        "answer = 42  # nosec B310; nosec\n",
        encoding="utf-8",
    )
    assert scan(tmp_path, ("src",)) == []


def test_missing_sources_and_unreadable_files_fail(tmp_path: Path, source: Path) -> None:
    assert "missing source directory" in scan(tmp_path, ("missing",))[0]
    source.write_bytes(b"\xff\xfe\xff")
    assert "cannot inspect comments" in scan(tmp_path, ("src",))[0]


def test_workspace_member_added_without_editing_allowlist_is_scanned(
    source: Path, tmp_path: Path
) -> None:
    for package in ("bridge", "connectors/eventkit", "connectors/new-app"):
        location = tmp_path / package / "src" / "example.py"
        location.parent.mkdir(parents=True)
        location.write_text("answer = 42\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["bridge", "connectors/*"]\n',
        encoding="utf-8",
    )
    assert production_roots(tmp_path) == (
        "bridge/src",
        "connectors/eventkit/src",
        "connectors/new-app/src",
        "src",
    )
    target = tmp_path / "connectors/new-app/src/example.py"
    target.write_text("answer = 42  # nosec\n", encoding="utf-8")
    assert any("connectors/new-app" in message for message in scan(tmp_path))


def test_a_file_beside_the_packages_is_not_a_workspace_member(tmp_path: Path) -> None:
    """A README matches ``connectors/*`` without being a package (the connector docs, #1981)."""
    for package in ("bridge", "connectors/eventkit"):
        location = tmp_path / package / "src" / "example.py"
        location.parent.mkdir(parents=True)
        location.write_text("answer = 42\n", encoding="utf-8")
    (tmp_path / "connectors/README.md").write_text("# Connectors\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["bridge", "connectors/*"]\n',
        encoding="utf-8",
    )
    assert production_roots(tmp_path) == ("bridge/src", "connectors/eventkit/src", "src")


def test_a_glob_that_matches_only_files_still_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["connectors/*"]\n', encoding="utf-8"
    )
    (tmp_path / "connectors").mkdir()
    (tmp_path / "connectors/README.md").write_text("# Connectors\n", encoding="utf-8")
    assert "unmatched uv workspace member" in scan(tmp_path)[0]


def test_unregistered_or_missing_workspace_fails_closed(source: Path, tmp_path: Path) -> None:
    assert "cannot determine production roots" in scan(tmp_path)[0]
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["new-missing-package"]\n', encoding="utf-8"
    )
    assert "unmatched uv workspace member" in scan(tmp_path)[0]
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["../outside"]\n', encoding="utf-8"
    )
    assert "cannot determine production roots" in scan(tmp_path)[0]


def test_missing_workspace_source_directory_is_not_green(source: Path, tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["bridge"]\n', encoding="utf-8"
    )
    (tmp_path / "bridge").mkdir()
    assert "missing source directory: bridge/src" in scan(tmp_path)
