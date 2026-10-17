"""Tests for the release verification script (contracts/scripts/verify_release.py)."""

from pathlib import Path

import pytest

from contracts.scripts import verify_release


def _write_pyproject(path: Path, version: str, *, with_project: bool = True) -> None:
    if not with_project:
        path.write_text("[tool.uv]\n")
        return
    path.write_text(f'[project]\nname = "ppma-contracts"\nversion = "{version}"\n')


def test_read_pyproject_version(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _write_pyproject(pyproject, "0.2.0")
    assert verify_release.read_pyproject_version(pyproject) == "0.2.0"


def test_read_pyproject_version_rejects_missing_project(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _write_pyproject(pyproject, "0.2.0", with_project=False)
    with pytest.raises(ValueError, match="no \\[project\\]"):
        verify_release.read_pyproject_version(pyproject)


def test_read_pyproject_version_rejects_missing_version(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "ppma-contracts"\n')
    with pytest.raises(ValueError, match=r"no project\.version"):
        verify_release.read_pyproject_version(pyproject)


def test_changelog_release_notes_extracts_dated_body() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — 2026-10-09\n- added\n- fixed\n\n## 0.1.0\n- old\n"
    assert verify_release.changelog_release_notes(changelog, "0.2.0") == "- added\n- fixed\n"


def test_changelog_release_notes_rejects_missing_section() -> None:
    changelog = "# Changelog\n\n## 0.1.0\n- old\n"
    with pytest.raises(ValueError, match=r"no section for 0\.2\.0"):
        verify_release.changelog_release_notes(changelog, "0.2.0")


def test_changelog_release_notes_rejects_unreleased_heading() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — unreleased\n- thing\n"
    with pytest.raises(ValueError, match="Date it before releasing"):
        verify_release.changelog_release_notes(changelog, "0.2.0")


def test_changelog_release_notes_rejects_unreleased_case_insensitive() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — Unreleased\n- thing\n"
    with pytest.raises(ValueError, match="unreleased"):
        verify_release.changelog_release_notes(changelog, "0.2.0")


def _make_release_files(tmp_path: Path) -> tuple[Path, Path]:
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    _write_pyproject(pyproject, "0.2.0")
    changelog.write_text("# Changelog\n\n## 0.2.0 — 2026-10-09\n- added\n")
    return pyproject, changelog


def test_verify_rejects_unexpected_tag_prefix(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    with pytest.raises(ValueError, match="unexpected tag"):
        verify_release.verify("v0.2.0", pyproject=pyproject, changelog=changelog)


def test_verify_rejects_version_mismatch(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    with pytest.raises(ValueError, match=r"!= contracts/pyproject\.toml"):
        verify_release.verify("contracts-v0.1.0", pyproject=pyproject, changelog=changelog)


def test_verify_accepts_matching_tag(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    version, notes = verify_release.verify(
        "contracts-v0.2.0", pyproject=pyproject, changelog=changelog
    )
    assert version == "0.2.0"
    assert notes == "- added\n"


def test_parse_version_rejects_non_semver() -> None:
    assert verify_release.parse_version("0.10.2") == (0, 10, 2)
    with pytest.raises(ValueError, match=r"not X\.Y\.Z"):
        verify_release.parse_version("0.2")


def test_plan_owes_nothing_when_the_version_is_tagged(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    tags = ["contracts-v0.1.0", "contracts-v0.2.0"]
    assert verify_release.plan(tags, pyproject=pyproject, changelog=changelog) is None


def test_plan_owes_a_newer_version(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    owed = verify_release.plan(["contracts-v0.1.0"], pyproject=pyproject, changelog=changelog)
    assert owed == ("contracts-v0.2.0", "- added\n")


def test_plan_owes_the_first_release(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    owed = verify_release.plan([], pyproject=pyproject, changelog=changelog)
    assert owed is not None
    assert owed[0] == "contracts-v0.2.0"


def test_plan_compares_versions_numerically(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    _write_pyproject(pyproject, "0.10.0")
    changelog.write_text("# Changelog\n\n## 0.10.0 — 2026-10-18\n- more\n")
    owed = verify_release.plan(
        ["contracts-v0.9.0", "contracts-vnot-a-version"], pyproject=pyproject, changelog=changelog
    )
    assert owed == ("contracts-v0.10.0", "- more\n")


def test_plan_rejects_a_version_older_than_the_newest_release(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    with pytest.raises(ValueError, match=r"not newer than the newest release contracts-v0\.3\.0"):
        verify_release.plan(["contracts-v0.3.0"], pyproject=pyproject, changelog=changelog)


def test_plan_rejects_an_undated_section(tmp_path: Path) -> None:
    pyproject, changelog = _make_release_files(tmp_path)
    _write_pyproject(pyproject, "0.3.0")
    changelog.write_text("# Changelog\n\n## Unreleased\n- next\n\n## 0.2.0 — 2026-10-09\n")
    with pytest.raises(ValueError, match=r"no section for 0\.3\.0"):
        verify_release.plan(["contracts-v0.2.0"], pyproject=pyproject, changelog=changelog)


def test_plan_reads_the_real_package_with_its_tags() -> None:
    """main's own version and CHANGELOG verify (a released version owes nothing)."""
    version = verify_release.read_pyproject_version()
    assert verify_release.plan([f"contracts-v{version}"]) is None
    owed = verify_release.plan([])
    assert owed is not None
    assert owed[0] == f"contracts-v{version}"
