"""#2055: the biweekly endurance cases, proved on the fake row (no model call, invariant 12).

Each checked-in biweekly endurance case runs end to end offline: a fresh PPMA on the
configured engine seam over real SQLite, graceful restarts and a SIGKILL, repeated engine
outages decided by restore alone, an attachment-sized burst with the direct request still
answered, and the disk-full in-suite row's storage probe. A tampered expectation fails
instead of passing, and a live backend or a nonzero call ceiling is refused before any
build — exactly as the weekly recovery rows' tests pin them (#2048, #2315 F12).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import missions_run
from tests.scenarios import runtime_entrypoint as runtime
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_CASES = (
    "mixed-session-compressed",
    "large-history-burst-compressed",
    "repeated-outage-shutdown",
)


def _case(case_id: str) -> tuple[Scenario, Case]:
    for scenario, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return scenario, case
    raise AssertionError(case_id)


def _checked_in(case_id: str) -> Case:
    return _case(case_id)[1]


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


@pytest.mark.parametrize("case_id", RUNTIME_CASES)
def test_an_endurance_case_runs_end_to_end_on_the_fake_row(tmp_path: Path, case_id: str) -> None:
    """Admission alone does not run a case — each biweekly endurance row must, offline."""
    case = _checked_in(case_id)
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def test_the_disk_full_case_runs_in_suite(tmp_path: Path) -> None:
    """The storage-seam probe exports its observations and every predicate holds."""
    case = _checked_in("disk-full-commit-rolls-back")
    assert case.implementation == "in-suite"
    result = missions_run.execute(case, tmp_path / "case", live=False)
    assert result["verdict"] == "PASS"
    assert result["predicates"] == [True] * len(case.predicates)


def test_the_mixed_session_keeps_every_event_decided_once(tmp_path: Path) -> None:
    """Across restarts, an outage and a crash, no accepted event is lost or duplicated."""
    case = _checked_in("mixed-session-compressed")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert ledger.count('"type": "fake.note"') == 4
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["engine_faults"]["dead_calls"] == 5
    assert status["state"] == "idle"


def test_a_tampered_endurance_expectation_fails_instead_of_passing(tmp_path: Path) -> None:
    """A counterexample: the repeated-outage case must not read as losing the parked event."""
    case = _checked_in("repeated-outage-shutdown")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"ledger": {"kind": "event", "count": "==0"}}]
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [False], "a restore must decide the parked event, not drop it"


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("mixed-session-compressed").model_dump(mode="json")
    receipt = runtime.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 1,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {
        "blocked": "the runtime entrypoint runs the fake row alone",
        "calls_used": 0,
    }
