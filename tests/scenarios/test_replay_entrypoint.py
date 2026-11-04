"""#2044: the zero-network replay entrypoint, proved on the fake row (invariant 12).

The checked-in replay case records one two-app take and replays it with every live-engine
constructor trapped: the receipt is green only when both takes accepted every event, the
replayed domain ledger and surface match the recording exactly, and the replay spent zero
live asks against real cassette hits. Unsupported shapes are refused before any build,
never half run, and every trap the entrypoint installs is restored afterwards.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import ppma.bootstrap as bootstrap
import ppma.bootstrap.wiring as wiring
from tests.scenarios import replay_entrypoint as replay
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.replay_entrypoint import _ULID_ATTR
from tests.scenarios.schema import Case, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/replay_entrypoint.py::run_case"


def _case(case_id: str) -> Case:
    for _, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return case
    raise AssertionError(case_id)


def _checked_in(case_id: str) -> Case:
    return _case(case_id)


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


def test_the_replay_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """Record once, replay trapped: the same domain flow with zero live asks."""
    case = _checked_in("replay-completes-with-engines-trapped")
    receipt = replay.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 2
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["replay"]["same_domain"] is True
    assert status["replay"]["live_asks"] == 0
    assert status["replay"]["hits_asks"] >= 1
    assert status["replay"]["recorded_asks"] >= 1
    # Spec §7.3: the log carries the driver tail, never only problem lines.
    log = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert log.rstrip().endswith("unsettled: 0")


def test_a_take_exception_is_a_failing_case_not_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec §7.2: a failure inside a take (a fired trap, a refused event) is a failing
    case with failure_code step_failed, never a BLOCKED runner-unavailable receipt."""
    case = _checked_in("replay-completes-with-engines-trapped")

    async def boom(self: Any, cassette: Any, *, replay: bool) -> None:
        raise RuntimeError("synthetic take failure")

    monkeypatch.setattr(replay._Run, "take", boom)
    receipt = replay.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert "blocked" not in receipt
    assert receipt["hard_invariants"] is False
    assert receipt["failure_code"] == "step_failed"
    assert receipt["calls_used"] == 0


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("replay-completes-with-engines-trapped").model_dump(mode="json")
    receipt = replay.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 1,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {"blocked": "the replay entrypoint runs the fake row alone", "calls_used": 0}


def test_a_nonzero_call_ceiling_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("replay-completes-with-engines-trapped").model_dump(mode="json")
    receipt = replay.run_case(
        case, {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)}
    )
    assert receipt == {"blocked": "the offline row spends no calls", "calls_used": 0}


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"setup": {"profile": "fresh", "engine_faults": {"transient": 1}}}, "setup keys"),
        ({"setup": {"profile": "seeded"}}, "only a fresh profile"),
        ({"steps": [{"request": "why?"}]}, "event steps only"),
        ({"steps": [{"wait": "settled"}]}, "event steps only"),
        (
            {
                "predicates": [
                    {"ledger": {"kind": "event", "type": "x.note", "count": "==1"}},
                    {"surface": {"category": "fact"}},
                ]
            },
            "predicate surface",
        ),
        (
            {"steps": [{"event": {"app": "notes", "type": "x.note", "payload": {}, "id": "nope"}}]},
            "ULID",
        ),
        (
            {
                "steps": [
                    {
                        "event": {
                            "app": "notes",
                            "type": "x.note",
                            "payload": {},
                            "occurred_at": "2026-10-20T12:00:00+00:00",
                        }
                    }
                ]
            },
            "pins its own clock",
        ),
        (
            {
                "steps": [
                    {"event": {"app": "notes", "type": "x.note", "payload": ["not", "a", "map"]}}
                ]
            },
            "mapping",
        ),
    ],
)
def test_an_unsupported_case_is_blocked_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], reason: str
) -> None:
    monkeypatch.setattr(replay, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in("replay-completes-with-engines-trapped"), **change)
    receipt = replay.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert reason in receipt["blocked"]


def test_every_replay_case_is_automated_and_admitted() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == ENTRYPOINT
    }
    assert automated == {"replay-completes-with-engines-trapped"}
    case = _checked_in("replay-completes-with-engines-trapped")
    assert case.implementation == "automated"
    assert case.status == "probation"
    assert case.tier == "nightly"
    assert case.backends == ["fake"]
    events = replay._admit(case)
    assert len(events) == 2


def test_a_tampered_domain_expectation_fails_instead_of_passing(tmp_path: Path) -> None:
    """A counterexample: the replayed flow must not read as a different domain trace."""
    case = _checked_in("replay-completes-with-engines-trapped")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"status": {"path": "replay.same_domain", "value": False}}]
    receipt = replay.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 2
    assert receipt["predicates"] == [False]


def test_the_entrypoint_restores_every_engine_constructor_and_clock(
    tmp_path: Path,
) -> None:
    """The wiring traps and the pinned clock/ULID sources never leak past the attempt."""
    before = {name: getattr(wiring, name) for name in replay.TRAPPED_CONSTRUCTORS}
    fixed_wire = bootstrap._wire
    fixed_utcnow = bootstrap._utcnow
    fixed_ulid = getattr(bootstrap, _ULID_ATTR)
    case = _checked_in("replay-completes-with-engines-trapped")
    receipt = replay.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["hard_invariants"] is True
    assert {name: getattr(wiring, name) for name in replay.TRAPPED_CONSTRUCTORS} == before
    assert bootstrap._wire is fixed_wire
    assert bootstrap._utcnow is fixed_utcnow
    assert getattr(bootstrap, _ULID_ATTR) is fixed_ulid
