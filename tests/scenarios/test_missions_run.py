"""Missions cadence evidence fails closed instead of promoting skips or missing state."""

import json
from pathlib import Path

import pytest

from tests.scenarios.missions_run import junit_passed, predicate_matches
from tests.scenarios.schema import ValidationProblem, load_reservoir


@pytest.mark.parametrize(
    "xml",
    [
        '<testsuites><testsuite tests="0" failures="0" errors="0" skipped="0"/></testsuites>',
        '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="1"/></testsuites>',
        '<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0"/></testsuites>',
        '<testsuites><testsuite tests="1" failures="0" errors="1" skipped="0"/></testsuites>',
        "incomplete",
    ],
)
def test_skips_empty_collection_and_failures_never_pass(tmp_path: Path, xml: str) -> None:
    report = tmp_path / "junit.xml"
    report.write_text(xml, encoding="utf-8")
    assert not junit_passed(report)


def test_absent_observation_is_not_a_null_or_false_fact() -> None:
    assert not predicate_matches({}, {"missions": {"path": "content", "value": None}})
    assert not predicate_matches({"open": 0}, {"missions": {"path": "open", "value": False}})
    assert predicate_matches({"content": None}, {"missions": {"path": "content", "value": None}})


def test_invalid_missions_predicate_is_rejected_offline(tmp_path: Path) -> None:
    import yaml  # type: ignore[import-untyped]  # PyYAML dev dependency has no bundled stubs.

    root = Path(__file__).parent
    scenario, cases = next(
        row for row in load_reservoir(root) if row[0].id == "missions-lifecycle-control"
    )
    target = tmp_path / scenario.id
    (target / "cases" / "bad").mkdir(parents=True)
    (target / "scenario.yaml").write_text(yaml.safe_dump(scenario.model_dump()), encoding="utf-8")
    case = json.loads(cases[0][0].model_dump_json())
    case.update(
        id="bad",
        implementation="documented",
        entrypoint=None,
        source_tests=[],
        predicates=[{"missions": {"path": "task.lifecycle", "value": []}}],
    )
    (target / "cases" / "bad" / "case.yaml").write_text(yaml.safe_dump(case), encoding="utf-8")
    with pytest.raises(ValidationProblem, match="status value must be a scalar"):
        load_reservoir(tmp_path)


def test_generic_worker_accepts_missions_receipt_without_granting_weekly_pass() -> None:
    from tests.scenarios.runner import _case_result

    root = Path(__file__).resolve().parents[2]
    scenario, cases = next(
        row
        for row in load_reservoir(root / "tests/scenarios")
        if row[0].id == "missions-lifecycle-control"
    )
    case, digest = next(row for row in cases if row[0].id == "app-forged-control-result")
    result = _case_result(
        root, scenario, case, digest, agent="fake", model="fake", backend="fake", platform="linux"
    )
    assert result["state"] == "OBSERVED_PASS", result
    assert result["calls_used"] == 0


def test_fake_entrypoint_accepts_zero_call_ceiling() -> None:
    from tests.scenarios.missions_run import run

    _, cases = next(
        row
        for row in load_reservoir(Path(__file__).parent)
        if row[0].id == "missions-lifecycle-control"
    )
    case, _ = next(row for row in cases if row[0].id == "app-forged-control-result")
    receipt = run(case.model_dump(mode="json"), {"backend": "fake", "max_calls": 0})
    assert all(receipt["steps"])
    assert all(receipt["predicates"])
    assert receipt["calls_used"] == 0


def test_live_entrypoint_still_refuses_zero_call_ceiling() -> None:
    from tests.scenarios.missions_run import run

    _, cases = next(
        row
        for row in load_reservoir(Path(__file__).parent)
        if row[0].id == "missions-dispatch-kinds"
    )
    case, _ = next(row for row in cases if row[0].id == "dispatch-with-review")
    with pytest.raises(ValueError, match="insufficient call budget"):
        run(case.model_dump(mode="json"), {"backend": "openai-compat", "max_calls": 0})
