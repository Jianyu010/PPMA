"""Tests for the contract breaking-change gate (contracts/scripts/breaking.py)."""

import shutil
import subprocess
from collections.abc import Callable

import pytest

from contracts.scripts import breaking


class _FakeCompleted:
    """Minimal stand-in for the ``subprocess.CompletedProcess`` values read by ``breaking.main``."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


_Run = Callable[[list[str]], _FakeCompleted]


def _fake_run_for(merged: str, points_at: str = "") -> _Run:
    """Return a fake ``_run`` answering the two ``git tag`` calls with stubbed output."""

    def run(args: list[str]) -> _FakeCompleted:
        if "--merged" in args:
            return _FakeCompleted(0, stdout=merged)
        if "--points-at" in args:
            return _FakeCompleted(0, stdout=points_at)
        raise AssertionError(f"unexpected git args: {args!r}")

    return run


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


def test_changelog_section_error_accepts_dated_section() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — 2026-10-09\n- something\n"
    assert breaking.changelog_section_error(changelog, "0.2.0") is None


def test_changelog_section_error_accepts_unreleased_section() -> None:
    changelog = "# Changelog\n\n## 0.2.0 — unreleased\n- something\n"
    assert breaking.changelog_section_error(changelog, "0.2.0") is None


def test_changelog_section_error_missing_section() -> None:
    changelog = "# Changelog\n\n## Unreleased\n"
    assert "no section for 0.2.0" in (breaking.changelog_section_error(changelog, "0.2.0") or "")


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


def test_evaluate_accepts_unreleased_changelog_section() -> None:
    ok, message = breaking.evaluate_breaking_change("0.1.0", "0.2.0", "## 0.2.0 — unreleased\n")
    assert ok
    assert "0.2.0" in message


def test_no_tag_path_skips_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(breaking, "_run", _fake_run_for(merged=""))
    assert breaking.main() == 0
    assert "skipping breaking-change check" in capsys.readouterr().out


def test_previous_tag_prefers_earlier_tag_when_head_is_tagged() -> None:
    # (a) HEAD tagged v0.2.0, earlier v0.1.0 -> base v0.1.0.
    assert (
        breaking.select_previous_tag(["contracts-v0.2.0", "contracts-v0.1.0"], ["contracts-v0.2.0"])
        == "contracts-v0.1.0"
    )


def test_previous_tag_returns_newest_when_head_untagged() -> None:
    # (b) HEAD untagged -> newest merged tag, even when git returns them out of order.
    assert (
        breaking.select_previous_tag(["contracts-v0.1.0", "contracts-v0.2.0"], [])
        == "contracts-v0.2.0"
    )


def test_previous_tag_returns_none_when_only_head_tag_exists() -> None:
    # (c) only HEAD's own tag -> no previous release, skip.
    assert breaking.select_previous_tag(["contracts-v0.2.0"], ["contracts-v0.2.0"]) is None


def test_previous_tag_ignores_non_contract_tag_at_head() -> None:
    # A non-contracts tag pointing at HEAD must not hide a real previous release.
    assert (
        breaking.select_previous_tag(
            ["contracts-v0.2.0", "contracts-v0.1.0"], ["release", "contracts-v0.2.0"]
        )
        == "contracts-v0.1.0"
    )


def test_previous_tag_sorts_by_semver_not_lexicographic() -> None:
    # "0.10.0" is a higher release than "0.9.0" even though "0.9.0" sorts later lexically.
    assert (
        breaking.select_previous_tag(["contracts-v0.9.0", "contracts-v0.10.0"], [])
        == "contracts-v0.10.0"
    )


def test_previous_tag_ignores_malformed_tags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A stray ``contracts-v*`` tag that is not MAJOR.MINOR.PATCH (e.g. a mistyped
    # ``contracts-v0.2``) is ignored with a warning rather than crashing the semver sort.
    assert (
        breaking.select_previous_tag(
            ["contracts-v0.2", "contracts-v1.beta", "contracts-v0.1.0"], []
        )
        == "contracts-v0.1.0"
    )
    err = capsys.readouterr().err
    assert "contracts-v0.2" in err
    assert "contracts-v1.beta" in err


def test_previous_tag_returns_none_when_only_malformed_tags_exist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert breaking.select_previous_tag(["contracts-v0.2"], []) is None
    assert "contracts-v0.2" in capsys.readouterr().err


def test_main_skips_when_only_head_tag_exists(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        breaking, "_run", _fake_run_for(merged="contracts-v0.2.0\n", points_at="contracts-v0.2.0\n")
    )
    assert breaking.main() == 0
    assert "skipping breaking-change check" in capsys.readouterr().out


def _stub_oasdiff(monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str = "") -> None:
    """Stub git up to the base spec and make the oasdiff run exit with ``returncode``."""

    def run(args: list[str]) -> _FakeCompleted:
        if "--merged" in args:
            return _FakeCompleted(0, stdout="contracts-v0.2.0\n")
        if "--points-at" in args:
            return _FakeCompleted(0)
        if args[:2] == ["git", "show"]:
            return _FakeCompleted(0, stdout='{"openapi": "3.1.0"}')
        raise AssertionError(f"unexpected git args: {args!r}")

    monkeypatch.setattr(breaking, "_run", run)
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/oasdiff")

    def oasdiff(args: list[str], **_kwargs: object) -> _FakeCompleted:
        level = args.index("--severity-levels")
        assert args[level + 1] == str(breaking.SEVERITY_LEVELS)
        return _FakeCompleted(returncode, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", oasdiff)


def test_main_reports_an_oasdiff_error_as_a_tool_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """oasdiff exit 102 means bad input, never a compatibility verdict."""
    _stub_oasdiff(monkeypatch, 102, stderr="failed to load spec")
    assert breaking.main() == 1
    err = capsys.readouterr().err
    assert "oasdiff failed with exit code 102" in err
    assert "failed to load spec" in err
    assert "breaking change detected" not in err


def test_main_passes_when_oasdiff_finds_no_break(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stub_oasdiff(monkeypatch, 0)
    assert breaking.main() == 0
    assert "no breaking changes vs contracts-v0.2.0" in capsys.readouterr().out


def test_severity_levels_make_an_added_response_enum_value_additive() -> None:
    """ADR-0024: the policy file lowers exactly this oasdiff rule, and nothing else."""
    rules = breaking.SEVERITY_LEVELS.read_text().split("\n")
    assert [line for line in rules if line.strip()] == ["response-property-enum-value-added info"]


def test_main_tells_how_to_install_a_missing_oasdiff(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1340: the hint names no Go package path (``.../cmd/oasdiff`` stopped resolving)."""
    _stub_oasdiff(monkeypatch, 0)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert breaking.main() == 1
    err = capsys.readouterr().err
    assert "oasdiff is required" in err
    assert "https://github.com/oasdiff/oasdiff/releases" in err
    assert "go install" not in err
