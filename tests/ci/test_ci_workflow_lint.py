"""A workflow file GitHub cannot parse fails loudly in the PR that breaks it (#1546).

GitHub rejects such a file at run creation: every push then makes a red run with no job, no log
and no check-run. These tests pin the offline checks that catch the defect classes seen so far.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_workflow_lint import check_expression, check_workflow, input_refs, main

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


@pytest.mark.parametrize(
    "expression",
    [
        "github.event_name != 'pull_request' || !github.event.pull_request.draft",
        "success() && steps.sync.outcome == 'success'",
        "fromJSON(needs.plan.outputs.matrix)[0]",
        "github.event.pull_request.labels.*.name",
        "contains(github.event.pull_request.labels.*.name, 'pr/hold')",
        "format('{0}-{1}', github.workflow, github.ref)",
        "inputs.days || 7",
        "-1 < 0x1F && 1.5e3 >= 2",
        "'it''s }} fine'",
        "steps.my-step.outputs.value",
        "matrix['os']",
        "null == false",
        "toJson(GitHub.event)",
    ],
)
def test_valid_expressions_pass(expression: str) -> None:
    assert check_expression(expression) == []


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("4 + 1", "'+'"),
        ("inputs.minutes * 2", "'*'"),
        ("10 / 2", "'/'"),
        ("4 - 1", "'-'"),
        ("github.ref ==", "end of expression"),
        ("(github.ref", "end of expression"),
        ("github.ref github.sha", "github"),
        ("'unterminated", "unterminated string"),
        ("nosuch.value", "unknown context 'nosuch'"),
        ("explode(github)", "unknown function 'explode'"),
    ],
)
def test_invalid_expressions_fail(expression: str, reason: str | None) -> None:
    errors = check_expression(expression)
    assert errors, expression
    if reason is not None:
        assert any(reason in error for error in errors), errors


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "w.yml"
    path.write_text(text, encoding="utf-8")
    return path


def test_arithmetic_in_a_field_fails(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "on: {workflow_dispatch: {}}\n"
        "jobs:\n  a:\n    runs-on: x\n    timeout-minutes: ${{ 4 + 1 }}\n"
        "    steps: [{run: 'true'}]\n",
    )
    errors = check_workflow(path)
    assert any("jobs.a.timeout-minutes" in error and "'+'" in error for error in errors), errors


def test_bare_if_is_an_expression_too(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "on: push\njobs:\n  a:\n    runs-on: x\n    if: github.run_attempt + 1\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert any("jobs.a.if" in error for error in check_workflow(path))


def test_unclosed_expression_fails(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "on: push\njobs:\n  a:\n    runs-on: x\n    steps: [{run: 'echo ${{ github.sha'}]\n",
    )
    assert any("unclosed" in error for error in check_workflow(path))


def test_input_undeclared_on_a_dispatch_trigger_fails(tmp_path: Path) -> None:
    # gui-report.yml as merged in #1531: a bare workflow_dispatch leaves inputs.soft_fail undefined.
    path = _write(
        tmp_path,
        "on:\n  workflow_dispatch:\n  workflow_call:\n"
        "    inputs: {soft_fail: {type: boolean, default: false}}\n"
        "jobs:\n  a:\n    runs-on: x\n    continue-on-error: ${{ inputs.soft_fail }}\n"
        "    steps: [{run: 'true'}]\n",
    )
    errors = check_workflow(path)
    assert any("inputs.soft_fail" in error and "workflow_dispatch" in error for error in errors)
    assert not any("workflow_call" in error for error in errors), errors


@pytest.mark.parametrize("on", ["workflow_dispatch", "[push, workflow_dispatch]"])
def test_input_used_with_a_scalar_or_list_dispatch_trigger_fails(tmp_path: Path, on: str) -> None:
    # Review F1: the scalar and list spellings declare workflow_dispatch with no inputs.
    path = _write(
        tmp_path,
        f"on: {on}\njobs:\n  a:\n    runs-on: x\n    if: inputs.run_me\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert any("inputs.run_me" in error for error in check_workflow(path))


def test_non_mapping_inputs_is_named_not_a_traceback(tmp_path: Path) -> None:
    # Review F2.
    path = _write(
        tmp_path,
        "on: {workflow_dispatch: {inputs: [foo]}}\njobs:\n  a:\n    runs-on: x\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert any("on.workflow_dispatch.inputs is not a mapping" in e for e in check_workflow(path))


def test_inputs_text_inside_a_string_literal_is_not_a_reference(tmp_path: Path) -> None:
    # Review F3.
    path = _write(
        tmp_path,
        "on: [push, workflow_dispatch]\njobs:\n  a:\n    runs-on: x\n"
        "    if: contains(github.event.head_commit.message, 'inputs.soft_fail')\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert check_workflow(path) == []


@pytest.mark.parametrize(
    ("expression", "refs"),
    [
        ("inputs.soft_fail", {"soft_fail"}),
        ("inputs['soft_fail'] || inputs.days", {"soft_fail", "days"}),
        ("contains(github.event.head_commit.message, 'inputs.soft_fail')", set()),
        ("github.event.inputs.days", set()),
        ("INPUTS.Days", {"Days"}),
    ],
)
def test_input_refs_come_from_tokens(expression: str, refs: set[str]) -> None:
    # Review F3 and F4: quoted text is not a reference; the quoted index name is.
    assert input_refs(expression) == refs


def test_bracket_input_declared_passes(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "on:\n  workflow_dispatch:\n    inputs: {soft_fail: {type: boolean}}\n"
        "jobs:\n  a:\n    runs-on: x\n    continue-on-error: ${{ inputs['soft_fail'] }}\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert check_workflow(path) == []


def test_input_declared_on_every_trigger_passes(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "on:\n  push:\n  workflow_dispatch:\n    inputs: {soft_fail: {type: boolean}}\n"
        "jobs:\n  a:\n    runs-on: x\n    continue-on-error: ${{ inputs.soft_fail }}\n"
        "    steps: [{run: 'true'}]\n",
    )
    assert check_workflow(path) == []


def test_unparseable_yaml_fails(tmp_path: Path) -> None:
    path = _write(tmp_path, "on: push\njobs:\n  a: [unclosed\n")
    assert any("YAML" in error for error in check_workflow(path))


def test_missing_jobs_fails(tmp_path: Path) -> None:
    path = _write(tmp_path, "on: push\n")
    assert any("jobs" in error for error in check_workflow(path))


def test_every_workflow_in_the_repository_passes() -> None:
    paths = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    assert paths
    errors = [error for path in paths for error in check_workflow(path)]
    assert errors == []


def test_main_reports_and_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "on: push\njobs:\n  a:\n    runs-on: x\n    timeout-minutes: ${{ 1 + 1 }}\n")
    assert main(["--dir", str(tmp_path), "--no-actionlint"]) == 1
    assert "w.yml" in capsys.readouterr().err


def test_main_passes_a_clean_directory(tmp_path: Path) -> None:
    _write(tmp_path, "on: push\njobs:\n  a:\n    runs-on: x\n    steps: [{run: 'true'}]\n")
    assert main(["--dir", str(tmp_path), "--no-actionlint"]) == 0


def test_make_lint_runs_the_workflow_check() -> None:
    # Through `make lint`, so the required `check` job runs it with no extra CI step.
    makefile = (WORKFLOWS.parents[1] / "Makefile").read_text(encoding="utf-8")
    assert "lint: security-suppressions workflow-lint " in makefile
    assert "\tpython scripts/ci_workflow_lint.py\n" in makefile.replace("$(RUN) ", "")
