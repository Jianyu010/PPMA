"""Missions cadence evidence fails closed instead of promoting skips or missing state."""

import json
from pathlib import Path
from typing import Any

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


def test_generic_worker_accepts_missions_receipt_without_granting_weekly_pass(
    tmp_path: Path,
) -> None:
    from tests.scenarios.runner import _case_result

    root = Path(__file__).resolve().parents[2]
    scenario, cases = next(
        row
        for row in load_reservoir(root / "tests/scenarios")
        if row[0].id == "missions-lifecycle-control"
    )
    case, digest = next(row for row in cases if row[0].id == "app-forged-control-result")
    result = _case_result(
        root,
        scenario,
        case,
        digest,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
        evidence_dir=tmp_path,
    )
    assert result["state"] == "OBSERVED_PASS", result
    assert result["calls_used"] == 0
    # #2040: the attempt exports the evidence its assertions used, inside the attempt root.
    attempt = tmp_path / "missions-lifecycle-control" / "app-forged-control-result"
    assert (attempt / "junit.xml").is_file()
    assert (attempt / "pytest.log").is_file()
    observation = json.loads((attempt / "missions.json").read_text(encoding="utf-8"))
    assert observation["mission_state_unchanged"] is True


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


def _fake_case(tmp_path: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    """A one-test entrypoint run through the real adapter, offline (fake: no model call)."""

    _, cases = next(
        row
        for row in load_reservoir(Path(__file__).parent)
        if row[0].id == "missions-lifecycle-control"
    )
    case, _ = next(row for row in cases if row[0].id == "app-forged-control-result")
    entry = tmp_path / "test_entry.py"
    entry.write_text(body, encoding="utf-8")
    monkeypatch.setattr("tests.scenarios.missions_run._entrypoint_file", lambda *_: entry)
    setup = {**case.setup, "pytest_entrypoint": f"{entry}::test_it"}
    return case.model_copy(update={"setup": setup}), tmp_path / "out"


_RATE_LIMITED = """
import urllib.error
from ppma.hyper_agent.adapters.agents.llm_client import LLMTransientError
from tests.live.test_live import Counting
import asyncio

class Limited:
    name = "limited"
    async def ask(self, request):
        try:
            raise urllib.error.HTTPError("u", {code}, "x", None, None)
        except urllib.error.HTTPError as exc:
            raise LLMTransientError("failed") from exc

def test_it():
    counter = Counting(Limited())
    try:
        asyncio.run(counter.ask(None))
    except LLMTransientError:
        pass
    assert counter.requests
"""


def test_rate_limited_only_failure_is_blocked_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.scenarios import missions_run

    case, out = _fake_case(tmp_path, _RATE_LIMITED.replace("{code}", "429"), monkeypatch)
    result = missions_run.execute(case, out, live=False)
    assert result == {"verdict": "BLOCKED", "reason": "model_gateway_rate_limited"}


def test_other_provider_failure_stays_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.scenarios import missions_run

    case, out = _fake_case(tmp_path, _RATE_LIMITED.replace("{code}", "500"), monkeypatch)
    result = missions_run.execute(case, out, live=False)
    assert result == {"verdict": "FAIL", "reason": "entrypoint_failed_or_skipped"}


def test_run_persists_attempt_evidence_into_the_artifact_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040: an attempt exports the evidence its assertions used, never only a verdict."""
    from tests.scenarios import missions_run

    body = """
import json
import os

def test_it():
    with open(os.environ["PPMA_MISSIONS_OBSERVATION"], "w", encoding="utf-8") as handle:
        json.dump(
            {
                "mission_state_unchanged": True,
                "internal_receipt_absent": True,
                "real_mission_calls": 0,
            },
            handle,
        )
"""
    case, out = _fake_case(tmp_path, body, monkeypatch)
    receipt = missions_run.run(
        case.model_dump(mode="json"),
        {"backend": "fake", "max_calls": 0, "artifact_dir": str(out)},
    )
    assert all(receipt["steps"])
    assert all(receipt["predicates"])
    assert receipt["calls_used"] == 0
    assert (out / "junit.xml").is_file()
    assert (out / "pytest.log").is_file()
    observation = json.loads((out / "missions.json").read_text(encoding="utf-8"))
    assert observation["mission_state_unchanged"] is True


def test_run_accepts_a_pre_created_empty_attempt_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040 F2: the runner's contract allows a pre-created empty attempt directory."""
    from tests.scenarios import missions_run

    body = """
import json
import os

def test_it():
    with open(os.environ["PPMA_MISSIONS_OBSERVATION"], "w", encoding="utf-8") as handle:
        json.dump(
            {
                "mission_state_unchanged": True,
                "internal_receipt_absent": True,
                "real_mission_calls": 0,
            },
            handle,
        )
"""
    case, out = _fake_case(tmp_path, body, monkeypatch)
    out.mkdir()  # the directory exists and is empty, as a pre-created attempt root may be
    receipt = missions_run.run(
        case.model_dump(mode="json"),
        {"backend": "fake", "max_calls": 0, "artifact_dir": str(out)},
    )
    assert all(receipt["predicates"])
    assert (out / "missions.json").is_file()


def test_run_never_reuses_a_populated_attempt_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040 F2: a populated directory holds another attempt's evidence; the verdict is kept
    but this attempt's evidence is not written over it."""
    from tests.scenarios import missions_run

    body = """
import json
import os

def test_it():
    with open(os.environ["PPMA_MISSIONS_OBSERVATION"], "w", encoding="utf-8") as handle:
        json.dump(
            {
                "mission_state_unchanged": True,
                "internal_receipt_absent": True,
                "real_mission_calls": 0,
            },
            handle,
        )
"""
    case, out = _fake_case(tmp_path, body, monkeypatch)
    out.mkdir()
    (out / "stale.txt").write_text("another attempt's evidence", encoding="utf-8")
    receipt = missions_run.run(
        case.model_dump(mode="json"),
        {"backend": "fake", "max_calls": 0, "artifact_dir": str(out)},
    )
    assert all(receipt["predicates"])
    assert not (out / "missions.json").exists()
    assert (out / "stale.txt").read_text(encoding="utf-8") == "another attempt's evidence"


def test_rate_limit_then_other_failure_is_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.scenarios import missions_run

    body = _RATE_LIMITED.replace("{code}", "429").replace(
        "    assert counter.requests\n",
        """    class Boom:
        name = "boom"

        async def ask(self, request):
            raise RuntimeError("x")

    counter._inner = Boom()
    try:
        asyncio.run(counter.ask(None))
    except RuntimeError:
        pass
    assert counter.requests
""",
    )
    case, out = _fake_case(tmp_path, body, monkeypatch)
    result = missions_run.execute(case, out, live=False)
    assert result == {"verdict": "FAIL", "reason": "entrypoint_failed_or_skipped"}
