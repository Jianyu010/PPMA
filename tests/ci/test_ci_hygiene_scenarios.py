"""Strict offline negatives for Issue #1292's advisory feature regression policy."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_hygiene import (
    PROTECTED_RESERVOIR_ISSUE,
    Report,
    ScenarioPolicyContext,
    check,
    closing_issues,
)

TITLE = "ci(hygiene): guard feature scenarios"
DECLARATION = "Use cases: not needed, because this changes CI metadata only"
COVERAGE = "Use cases: updated core-confidence/clear-command"
CASE = "tests/scenarios/core-confidence/cases/clear-command/case.yaml"
SCENARIO = "tests/scenarios/core-confidence/scenario.yaml"


def context(
    *,
    feature: bool = False,
    approved: bool = False,
    mode: str = "report-only",
    statuses: dict[str, str] | None = None,
    known: bool = True,
) -> ScenarioPolicyContext:
    return ScenarioPolicyContext(
        repository="Jianyu010/PPMA",
        issue_labels={42: {"type/feature"} if feature else {"type/bug"}} if known else {42: None},
        changed_statuses=statuses or {},
        maintainer_approved=approved,
        mode=mode,
    )


def report(
    body: str,
    files: list[str],
    root: Path,
    *,
    feature: bool = False,
    approved: bool = False,
    mode: str = "report-only",
    statuses: dict[str, str] | None = None,
    known: bool = True,
) -> Report:
    return check(
        TITLE,
        body,
        files,
        root,
        scenario_context=context(
            feature=feature, approved=approved, mode=mode, statuses=statuses, known=known
        ),
    )


def test_feature_close_without_case_warns_only_in_report_mode(tmp_path: Path) -> None:
    r = report("Closes #42", ["src/ppma/x.py"], tmp_path, feature=True)
    assert not r.errors
    assert any("Closing feature" in w for w in r.warnings)
    assert not report(
        "Closes #42", ["src/ppma/x.py"], tmp_path, feature=True, mode="enforce"
    ).warnings
    assert any(
        "Closing feature" in e
        for e in report(
            "Closes #42", ["src/ppma/x.py"], tmp_path, feature=True, mode="enforce"
        ).errors
    )


@pytest.mark.parametrize(
    "path",
    [CASE, "tests/scenarios/core-confidence/cases/clear-command/fixtures/sample.json"],
)
def test_feature_close_with_real_case_change_passes(tmp_path: Path, path: str) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\nfixtures: [fixtures/sample.json]\n", encoding="utf-8")
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if path != CASE:
        target.write_text("synthetic fixture\n", encoding="utf-8")
    r = report("Closes #42\n" + COVERAGE, [path], tmp_path, feature=True)
    assert not r.errors
    assert not r.warnings


def test_scenario_metadata_only_does_not_count_as_case(tmp_path: Path) -> None:
    path = tmp_path / SCENARIO
    path.parent.mkdir(parents=True)
    path.write_text("status: active\n", encoding="utf-8")
    assert any(
        "Closing feature" in w
        for w in report("Closes #42", [SCENARIO], tmp_path, feature=True).warnings
    )


@pytest.mark.parametrize(
    "path",
    [
        "tests/scenarios/README.md",
        "tests/scenarios/schema.py",
        "docs/specs/regression-scenarios.md",
    ],
)
def test_docs_or_validator_change_cannot_satisfy_feature(tmp_path: Path, path: str) -> None:
    assert any(
        "Closing feature" in w
        for w in report("Closes #42", [path], tmp_path, feature=True).warnings
    )


def test_feature_part_of_exempt_but_declares_use_cases(tmp_path: Path) -> None:
    r = report("Part of #42\n" + DECLARATION, ["src/ppma/x.py"], tmp_path, feature=True)
    assert not r.errors
    assert not r.warnings


def test_feature_exception_requires_nonplaceholder_reason_and_maintainer_approval(
    tmp_path: Path,
) -> None:
    base = "Closes #42\nUse cases: not needed, because "
    assert any(
        "Closing feature" in w
        for w in report(base + "<reason>", [], tmp_path, feature=True, approved=True).warnings
    )
    assert any(
        "Closing feature" in w
        for w in report(
            base + "Only a documentation clarification", [], tmp_path, feature=True
        ).warnings
    )
    r = report(
        base + "Only a documentation clarification", [], tmp_path, feature=True, approved=True
    )
    assert not r.errors
    assert not r.warnings


def test_bug_without_declaration_warns_and_with_declaration_passes(tmp_path: Path) -> None:
    assert any("Use cases" in w for w in report("Closes #42", [], tmp_path).warnings)
    assert not report("Closes #42\n" + DECLARATION, [], tmp_path).warnings


def test_part_of_missing_declaration_warns(tmp_path: Path) -> None:
    assert any("Use cases" in w for w in report("Part of #42", [], tmp_path, feature=True).warnings)


def test_case_retired_without_reason_warns_even_with_other_changes(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: retired\n", encoding="utf-8")
    r = report("Closes #42\n" + DECLARATION, [CASE], tmp_path)
    assert any("retired_reason" in w for w in r.warnings)
    case.write_text("status: retired\nretired_reason: Replaced by new case\n", encoding="utf-8")
    assert not report("Closes #42\n" + DECLARATION, [CASE], tmp_path).warnings


def test_deleting_case_or_scenario_requires_versioned_retirement(tmp_path: Path) -> None:
    for path in (CASE, SCENARIO):
        r = report("Closes #42\n" + DECLARATION, [path], tmp_path, statuses={path: "removed"})
        assert any("deletion loses retirement history" in w for w in r.warnings)
        assert not r.errors


def test_feature_case_deletion_does_not_count_as_new_regression(tmp_path: Path) -> None:
    r = report("Closes #42", [CASE], tmp_path, feature=True, statuses={CASE: "removed"})
    assert any("Closing feature" in w for w in r.warnings)


def test_protected_index_is_hard_error_even_in_report_only(tmp_path: Path) -> None:
    for word in ("Closes", "Fixes", "Resolves"):
        r = report(f"{word} #{PROTECTED_RESERVOIR_ISSUE}\n" + DECLARATION, [], tmp_path)
        assert any("must never be closed" in e for e in r.errors)
    assert not report(f"Refs #{PROTECTED_RESERVOIR_ISSUE}\n" + DECLARATION, [], tmp_path).errors


def test_cross_repository_closing_keyword_not_a_local_feature_or_index(tmp_path: Path) -> None:
    body = f"Closes another/repo#{PROTECTED_RESERVOIR_ISSUE}\n" + DECLARATION
    assert closing_issues(body, "Jianyu010/PPMA") == set()
    assert not report(body, [], tmp_path).errors


def test_missing_issue_metadata_does_not_assume_non_feature(tmp_path: Path) -> None:
    r = report("Closes #42\n" + DECLARATION, [], tmp_path, known=False)
    assert any("cannot verify linked issue labels" in w for w in r.warnings)


def test_report_only_warning_is_github_annotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import ci_hygiene

    monkeypatch.setattr(ci_hygiene, "changed_files", lambda _base: [])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    result = ci_hygiene.main(
        ["--title", TITLE, "--body", "Closes #42"], scenario_context=context(feature=True)
    )
    assert result == 0
    assert "::warning title=PR hygiene::scenario policy (report-only)" in capsys.readouterr().out


def test_null_retirement_reason_does_not_pass(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: 'retired'\nretired_reason: null\n", encoding="utf-8")
    r = report("Closes #42\n" + DECLARATION, [CASE], tmp_path)
    assert any("retired_reason" in w for w in r.warnings)


def test_retiring_only_case_is_not_new_feature_coverage(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: retired\nretired_reason: superseded\n", encoding="utf-8")
    r = report("Closes #42", [CASE], tmp_path, feature=True)
    assert any("Closing feature" in w for w in r.warnings)


@pytest.mark.parametrize(
    "bad",
    [
        "Use cases: TODO",
        "Use cases: not needed, because <reason>",
        "Use cases: not needed because metadata only",
        "Use cases: added <scenario/case>",
        "Use cases: added",
        "Use cases: updated foo",
        "Use cases: not needed, because TODO",
    ],
)
def test_invalid_or_placeholder_single_declaration_warns(tmp_path: Path, bad: str) -> None:
    r = report("Part of #42\n" + bad, [], tmp_path, feature=True)
    assert any("Use cases" in w for w in r.warnings)
    assert not r.errors


def test_duplicate_declaration_warns_even_with_one_valid_line(tmp_path: Path) -> None:
    r = report("Part of #42\n" + DECLARATION + "\n" + COVERAGE, [], tmp_path)
    assert any("exactly one" in w for w in r.warnings)


def test_legacy_scenarios_waiver_cannot_authorize_feature(tmp_path: Path) -> None:
    body = "Closes #42\nScenarios: none, because documentation-only change"
    r = report(body, [], tmp_path, feature=True, approved=True)
    assert any("Closing feature" in w for w in r.warnings)
    assert any("Use cases" in w for w in r.warnings)


def test_feature_requires_added_updated_token_even_when_case_changed(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\n", encoding="utf-8")
    r = report("Closes #42\n" + DECLARATION, [CASE], tmp_path, feature=True)
    assert any("Closing feature" in w for w in r.warnings)
    r = report("Closes #42\n" + COVERAGE, [CASE], tmp_path, feature=True)
    assert not r.warnings


def test_feature_declared_case_must_match_real_changed_case(tmp_path: Path) -> None:
    case = tmp_path / CASE
    case.parent.mkdir(parents=True)
    case.write_text("status: active\n", encoding="utf-8")
    r = report(
        "Closes #42\nUse cases: updated unrelated/not-the-case",
        [CASE],
        tmp_path,
        feature=True,
    )
    assert any("Closing feature" in w for w in r.warnings)


def test_single_valid_use_cases_action_is_stable(tmp_path: Path) -> None:
    from scripts.ci_hygiene import use_case_action

    assert use_case_action(DECLARATION) == "not needed"
    assert use_case_action(COVERAGE) == "updated"
    assert use_case_action("Use cases: TODO") is None
    assert use_case_action(DECLARATION + "\n" + COVERAGE) is None
