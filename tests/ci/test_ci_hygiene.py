"""PR hygiene rules (scripts/ci_hygiene.py, ADR-0021 tier 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_hygiene import check

GOOD_TITLE = "feat(runtime): durable timers"
GOOD_BODY = "Closes #92\n\nWhat and why."


def test_a_clean_pr_passes(tmp_path: Path) -> None:
    report = check(GOOD_TITLE, GOOD_BODY, ["src/ppma/runtime/x.py"], tmp_path)
    assert report.errors == []
    assert report.warnings == []


@pytest.mark.parametrize(
    "body",
    [
        "Closes #<!-- issue number -->",
        "no issue here",
        "",
        "see issue 12",
    ],
)
def test_a_pr_without_an_issue_link_fails(tmp_path: Path, body: str) -> None:
    assert any("links no issue" in e for e in check(GOOD_TITLE, body, [], tmp_path).errors)


@pytest.mark.parametrize(
    "body",
    ["Closes #1", "fixes Jianyu010/ppma-health-suite#60", "Part of #117", "Resolves #3."],
)
def test_issue_links_are_recognised(tmp_path: Path, body: str) -> None:
    assert check(GOOD_TITLE, body, [], tmp_path).errors == []


@pytest.mark.parametrize(
    "title", ["Update stuff", "feat:missing space", "Feat(api): caps", "perf(api): x", "style: y"]
)
def test_a_non_conventional_title_fails(tmp_path: Path, title: str) -> None:
    assert any("Conventional Commit" in e for e in check(title, GOOD_BODY, [], tmp_path).errors)


@pytest.mark.parametrize("title", ["ci: gate", "fix(api)!: break", "docs(adr,ci): x"])
def test_conventional_titles_pass(tmp_path: Path, title: str) -> None:
    assert check(title, GOOD_BODY, [], tmp_path).errors == []


def test_ci_sensitive_files_warn(tmp_path: Path) -> None:
    report = check(GOOD_TITLE, GOOD_BODY, [".github/workflows/ci.yml", "Makefile"], tmp_path)
    assert report.errors == []
    assert ".github/workflows/ci.yml, Makefile" in report.warnings[0]


def test_hand_edited_generated_contracts_fail(tmp_path: Path) -> None:
    (tmp_path / "contracts" / "generated").mkdir(parents=True)
    hand = check(GOOD_TITLE, GOOD_BODY, ["contracts/generated/openapi.json"], tmp_path)
    assert any("never hand-edited" in e for e in hand.errors)
    regen = check(
        GOOD_TITLE,
        GOOD_BODY,
        ["contracts/generated/openapi.json", "contracts/src/ppma_contracts/x.py"],
        tmp_path,
    )
    assert regen.errors == []
    assert any("docs/contract.md" in w for w in regen.warnings)


def test_contract_version_is_a_generation_input_but_unrelated_metadata_is_not(
    tmp_path: Path,
) -> None:
    (tmp_path / "contracts" / "generated").mkdir(parents=True)
    generated = "contracts/generated/openapi.json"
    release = check(GOOD_TITLE, GOOD_BODY, [generated, "contracts/pyproject.toml"], tmp_path)
    assert release.errors == []
    unrelated = check(GOOD_TITLE, GOOD_BODY, [generated, "pyproject.toml"], tmp_path)
    assert any("never hand-edited" in error for error in unrelated.errors)


def test_suite_personal_photos_fail(tmp_path: Path) -> None:
    (tmp_path / "data" / "test-photos").mkdir(parents=True)
    private = check(GOOD_TITLE, GOOD_BODY, ["data/photos/me.jpg"], tmp_path)
    assert any("personal data" in e for e in private.errors)
    stray = check(GOOD_TITLE, GOOD_BODY, ["scenarios/lunch.HEIC"], tmp_path)
    assert any("personal data" in e for e in stray.errors)
    ui_asset = check(GOOD_TITLE, GOOD_BODY, ["apps/diet/ui/public/icon.png"], tmp_path)
    assert ui_asset.errors == []
    unsourced = check(GOOD_TITLE, GOOD_BODY, ["data/test-photos/salad.jpg"], tmp_path)
    assert unsourced.errors == []
    assert any("SOURCES.md" in w for w in unsourced.warnings)


def test_repo_specific_rules_stay_off_elsewhere(tmp_path: Path) -> None:
    changed = ["contracts/generated/openapi.json", "data/photos/me.jpg"]
    assert check(GOOD_TITLE, GOOD_BODY, changed, tmp_path).errors == []
