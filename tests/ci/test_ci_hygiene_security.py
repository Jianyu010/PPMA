"""Offline tests for feature-case path proof and absent-tree fail-closed behavior."""

from pathlib import Path

import pytest

from scripts.ci_hygiene import Report, ScenarioPolicyContext, check

CTX = ScenarioPolicyContext(repository="Jianyu010/PPMA", issue_labels={42: {"type/feature"}})
CASE = "tests/scenarios/feature-one/cases/safe-case/case.yaml"
SCENARIO = "tests/scenarios/feature-one/scenario.yaml"
FIXTURE = "tests/scenarios/feature-one/cases/safe-case/fixtures/payload.json"


def result(root: Path, path: str) -> Report:
    return check(
        "ci(hygiene): guard",
        "Closes #42\nUse cases: updated feature-one/safe-case",
        [path],
        root,
        scenario_context=CTX,
    )


def test_scenario_only_does_not_count_as_case(tmp_path: Path) -> None:
    path = tmp_path / SCENARIO
    path.parent.mkdir(parents=True)
    path.write_text("status: active\n")
    assert any("Closing feature" in w for w in result(tmp_path, SCENARIO).warnings)


def test_missing_case_path_does_not_count(tmp_path: Path) -> None:
    assert any("Closing feature" in w for w in result(tmp_path, CASE).warnings)


def test_real_case_counts(tmp_path: Path) -> None:
    path = tmp_path / CASE
    path.parent.mkdir(parents=True)
    path.write_text("status: active\n")
    assert not result(tmp_path, CASE).warnings


def test_retired_case_does_not_count(tmp_path: Path) -> None:
    path = tmp_path / CASE
    path.parent.mkdir(parents=True)
    path.write_text("status: retired\nretired_reason: replaced\n")
    assert any("Closing feature" in w for w in result(tmp_path, CASE).warnings)


def test_fixture_only_counts_when_declared_by_active_case(tmp_path: Path) -> None:
    path = tmp_path / FIXTURE
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    assert any("Closing feature" in w for w in result(tmp_path, FIXTURE).warnings)
    case = tmp_path / CASE
    case.write_text("status: active\nfixtures: [fixtures/payload.json]\n")
    assert not result(tmp_path, FIXTURE).warnings
    case.write_text("status: retired\nretired_reason: replaced\n")
    assert any("Closing feature" in w for w in result(tmp_path, FIXTURE).warnings)


@pytest.mark.parametrize(
    "path",
    [
        "tests/scenarios/feature-one/cases/safe-case/../other/case.yaml",
        "tests/scenarios/feature-one/cases/safe-case/fixtures/../../../../../../secret",
    ],
)
def test_traversal_path_never_counts(tmp_path: Path, path: str) -> None:
    assert any("Closing feature" in w for w in result(tmp_path, path).warnings)


def test_missing_changed_scenario_yaml_is_reported(tmp_path: Path) -> None:
    r = check(
        "ci(hygiene): guard",
        "Closes #42\nUse cases: not needed, because metadata only",
        [SCENARIO],
        tmp_path,
        scenario_context=ScenarioPolicyContext(
            repository="Jianyu010/PPMA",
            issue_labels={42: {"type/bug"}},
        ),
    )
    assert any("absent from the checked-out tree" in w for w in r.warnings)


def test_unvalidated_manual_case_md_does_not_satisfy_feature(tmp_path: Path) -> None:
    manual = "tests/scenarios/feature-one/cases/safe-case/case.md"
    path = tmp_path / manual
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: safe-case\nstatus: active\n---\n")
    assert any("Closing feature" in w for w in result(tmp_path, manual).warnings)


def test_symlink_case_yaml_does_not_count(tmp_path: Path) -> None:
    external = tmp_path.parent / (tmp_path.name + "-external-case.yaml")
    external.write_text("status: active\n", encoding="utf-8")
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.symlink_to(external)
    assert any("Closing feature" in w for w in result(tmp_path, CASE).warnings)


def test_symlink_fixture_does_not_count(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\n", encoding="utf-8")
    external = tmp_path.parent / (tmp_path.name + "-external-fixture.json")
    external.write_text("{}", encoding="utf-8")
    fixture = tmp_path / FIXTURE
    fixture.parent.mkdir()
    fixture.symlink_to(external)
    assert any("Closing feature" in w for w in result(tmp_path, FIXTURE).warnings)


def test_symlinked_case_directory_inside_repo_does_not_count(tmp_path: Path) -> None:
    real = tmp_path / "other-case"
    real.mkdir()
    (real / "case.yaml").write_text("status: active\n", encoding="utf-8")
    case = tmp_path / CASE
    case.parent.parent.mkdir(parents=True)
    case.parent.symlink_to(real, target_is_directory=True)
    assert any("Closing feature" in w for w in result(tmp_path, CASE).warnings)


def test_symlink_retirement_yaml_warns_without_following_link(tmp_path: Path) -> None:
    external = tmp_path.parent / (tmp_path.name + "-external-scenario.yaml")
    external.write_text("status: retired\nretired_reason: external\n", encoding="utf-8")
    target = tmp_path / SCENARIO
    target.parent.mkdir(parents=True)
    target.symlink_to(external)
    r = result(tmp_path, SCENARIO)
    assert any("or is a symlink" in w for w in r.warnings)


def test_unreferenced_fixture_does_not_satisfy_feature(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\nfixtures: []\n", encoding="utf-8")
    fixture = tmp_path / FIXTURE
    fixture.parent.mkdir()
    fixture.write_text("{}", encoding="utf-8")
    assert any("Closing feature" in w for w in result(tmp_path, FIXTURE).warnings)


def test_block_list_declared_fixture_counts(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\nfixtures:\n  - fixtures/payload.json\n", encoding="utf-8")
    fixture = tmp_path / FIXTURE
    fixture.parent.mkdir()
    fixture.write_text("{}", encoding="utf-8")
    assert not result(tmp_path, FIXTURE).warnings


def test_fixture_mentioned_only_in_comment_does_not_count(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\nfixtures: []\n# fixtures/payload.json\n", encoding="utf-8")
    fixture = tmp_path / FIXTURE
    fixture.parent.mkdir()
    fixture.write_text("{}", encoding="utf-8")
    assert any("Closing feature" in w for w in result(tmp_path, FIXTURE).warnings)
