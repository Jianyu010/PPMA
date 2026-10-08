"""Tests for the contract breaking-change gate (contracts/scripts/breaking.py)."""

import pytest

from contracts.scripts import breaking


class _FakeCompleted:
    """Minimal stand-in for the ``subprocess.CompletedProcess`` values read by ``breaking.main``."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _no_tag_run(args: list[str]) -> _FakeCompleted:
    del args
    return _FakeCompleted(returncode=1, stderr="fatal: No names found")


def test_parse_version_strips_pre_release_suffix() -> None:
    assert breaking.parse_version("0.2.1-rc1") == (0, 2, 1)
    assert breaking.parse_version("1.10.0") == (1, 10, 0)


def test_parse_version_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="not a semver"):
        breaking.parse_version("not-a-version")


def test_minor_bumped_detects_minor_increase() -> None:
    assert breaking.minor_bumped("0.1.0", "0.2.0")


def test_minor_bumped_rejects_patch_only() -> None:
    assert not breaking.minor_bumped("0.1.0", "0.1.1")


def test_minor_bumped_rejects_same_version() -> None:
    assert not breaking.minor_bumped("0.1.0", "0.1.0")


def test_changelog_heading_finds_heading() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — unreleased\n- something\n"
    assert breaking.changelog_heading(changelog, "0.2.0") == "## 0.2.0 — unreleased"


def test_changelog_heading_missing_version() -> None:
    changelog = "# Changelog\n\n## Unreleased\n"
    assert breaking.changelog_heading(changelog, "0.2.0") is None


def test_changelog_heading_does_not_prefix_match() -> None:
    changelog = "# Changelog\n\n## 0.2.0\n"
    assert breaking.changelog_heading(changelog, "0.2") is None


def test_changelog_release_error_accepts_dated_section() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — 2026-10-09\n- something\n"
    assert breaking.changelog_release_error(changelog, "0.2.0") is None


def test_changelog_release_error_missing_section() -> None:
    changelog = "# Changelog\n\n## Unreleased\n"
    assert "no section for 0.2.0" in (breaking.changelog_release_error(changelog, "0.2.0") or "")


def test_changelog_release_error_rejects_unreleased() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — unreleased\n- something\n"
    message = breaking.changelog_release_error(changelog, "0.2.0")
    assert message is not None
    assert "Date it before releasing" in message


def test_changelog_release_error_rejects_unreleased_case_insensitive() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — Unreleased\n- something\n"
    message = breaking.changelog_release_error(changelog, "0.2.0")
    assert message is not None
    assert "unreleased" in message.lower()


def test_evaluate_accepts_minor_bump_with_changelog() -> None:
    ok, message = breaking.evaluate_breaking_change("0.1.0", "0.2.0", "## 0.2.0\n")
    assert ok
    assert "0.2.0" in message


def test_evaluate_rejects_patch_only_change() -> None:
    ok, message = breaking.evaluate_breaking_change("0.1.0", "0.1.1", "## 0.1.1\n")
    assert not ok
    assert "MINOR" in message


def test_evaluate_rejects_missing_changelog_section() -> None:
    ok, message = breaking.evaluate_breaking_change("0.1.0", "0.2.0", "## Unreleased\n")
    assert not ok
    assert "CHANGELOG" in message


def test_evaluate_rejects_unreleased_changelog_section() -> None:
    ok, message = breaking.evaluate_breaking_change("0.1.0", "0.2.0", "## 0.2.0 — unreleased\n")
    assert not ok
    assert "Date it before releasing" in message


def test_no_tag_path_skips_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(breaking, "_run", _no_tag_run)
    assert breaking.main() == 0
    assert "skipping breaking-change check" in capsys.readouterr().out
