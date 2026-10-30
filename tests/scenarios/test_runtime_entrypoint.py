"""#2048: the runtime recovery entrypoint, proved on the fake row (no model call, invariant 12).

Each checked-in weekly recovery case runs end to end offline: a fresh PPMA on the configured
engine seam over real SQLite, the EngineManager switch through the real
``PUT /_local/engines/main`` route, graceful restarts and a SIGKILL mid-ingest — and the case's
predicates evaluate against what actually happened: the 429 burst absorbed inside one bounded
retry level with the engine still connected, the accepted event recorded and decided exactly
once across a crash, and the outage event parked pending until the saved engine's restore
decided it without a restart or a duplicate effect. Unsupported shapes are refused before any
build, never half run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import runtime_entrypoint as runtime
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/runtime_entrypoint.py::run_case"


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


def test_the_crash_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """SIGKILL mid-ingest loses nothing: the accepted event is recorded and decided once."""
    case = _checked_in("crash-mid-ingest-loses-nothing")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 5
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}
    # The crashed generation accepted the event before it died: the merged ledger must
    # still show it exactly once, not zero (lost) and not two (re-accepted on restart).
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert ledger.count('"type": "fake.note"') == 1


def test_the_gateway_429_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The burst burns inside one bounded retry level; the engine ends connected."""
    case = _checked_in("gateway-429-retries-connected")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 4
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    status = (tmp_path / "status.json").read_text(encoding="utf-8")
    assert '"permanent": 0' in status
    assert '"not_cleared": 0' in status


def test_the_outage_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """A dead engine parks the event; the saved engine's restore decides it without a restart."""
    case = _checked_in("outage-pending-then-restored")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 8
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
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


def test_a_nonzero_call_ceiling_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
    receipt = runtime.run_case(
        case,
        {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)},
    )
    assert receipt == {"blocked": "the offline row spends no calls", "calls_used": 0}


def test_a_missing_artifact_directory_raises(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
    with pytest.raises(ValueError, match="artifact directory"):
        runtime.run_case(case, {"backend": "fake", "agent": "fake", "max_calls": 0})


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "fresh", "import": "me.zip"}},
            "setup keys",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "seeded"}},
            "only a fresh profile",
        ),
        (
            "gateway-429-retries-connected",
            {"setup": {"profile": "fresh", "engine_faults": {"boom": 1}}},
            "engine_faults keys",
        ),
        (
            "gateway-429-retries-connected",
            {"setup": {"profile": "fresh", "engine_faults": {"transient": "two"}}},
            "non-negative integer",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "fresh", "engine_faults": {"hang_on": 7}}},
            "task name",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {
                        "event": {
                            "app": "notes",
                            "type": "fake.note",
                            "payload": {},
                            "bogus": True,
                        }
                    },
                ]
            },
            "event keys",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"steps": [{"engine": {"set": "fake"}}, {"request": "  "}]},
            "nonempty string",
        ),
        (
            "gateway-429-retries-connected",
            {"steps": [{"engine": {"set": "openai"}}]},
            "not an offline-row move",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"predicates": [{"surface": {"category": "fact"}}]},
            "predicate surface",
        ),
    ],
)
def test_an_unsupported_case_is_blocked_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0  # refused before any build: nothing could be spent
    assert reason in receipt["blocked"]


@pytest.mark.parametrize(
    ("case_id", "change"),
    [
        ("crash-mid-ingest-loses-nothing", {"fixtures": [{"import": "me.zip"}]}),
        ("gateway-429-retries-connected", {"steps": [{"restart": "now"}]}),
        (
            "outage-pending-then-restored",
            {"steps": [{"engine": {"set": "fake"}}, {"wait": {"for": "ever"}}]},
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"predicates": [{"status": {"path": "state", "value": "idle", "extra": True}}]},
        ),
    ],
)
def test_a_malformed_case_fails_closed_at_schema_validation(
    case_id: str, change: dict[str, Any]
) -> None:
    body = _mutated(_checked_in(case_id), **change)
    with pytest.raises(ValueError, match="validation error for Case"):
        Case.model_validate(body)


@pytest.mark.parametrize(
    "pin",
    [
        {"id": "not-a-ulid"},
        {"id": 7},
        {"occurred_at": "2026-10-20 09:00"},
        {"occurred_at": "2026-10-20T09:00:00"},  # no timezone
        {"occurred_at": 42},
    ],
)
def test_a_malformed_pinned_event_field_blocks_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: dict[str, Any]
) -> None:
    """#2048 reuses the pinned-event shape: a malformed pin blocks before any build."""
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built an invalid case"))
    event = {"app": "notes", "type": "fake.probe", "payload": {"text": "x"}, **pin}
    body = _mutated(
        _checked_in("crash-mid-ingest-loses-nothing"),
        steps=[{"engine": {"set": "fake"}}, {"event": event}],
        predicates=[{"ledger": {"kind": "event", "type": "fake.probe", "count": "==1"}}],
    )
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "event" in receipt["blocked"]


def test_every_runtime_case_is_automated_and_admitted() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == ENTRYPOINT
    }
    assert automated == {
        "crash-mid-ingest-loses-nothing",
        "gateway-429-retries-connected",
        "outage-pending-then-restored",
    }
    for case_id in automated:
        case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation"
        assert case.tier == "weekly"
        assert case.backends == ["fake"]
        runtime._admit(case)


def test_a_tampered_expectation_fails_instead_of_passing(tmp_path: Path) -> None:
    """A counterexample: the crash must not read as losing the accepted event."""
    case = _checked_in("crash-mid-ingest-loses-nothing")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"ledger": {"kind": "memory", "count": "==0"}}]
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 5
    assert receipt["predicates"] == [False], "a crash mid-ingest loses no accepted work"
