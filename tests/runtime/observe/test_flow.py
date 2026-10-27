"""Tests for ``FlowHolds``: rule-13 holds counted from committed decisions (ADR-0033, #437)."""

from datetime import UTC, datetime
from typing import Any

from ppma.core.observations import StateChangeObserved, StateObserved
from ppma.runtime.observe.flow import FlowHolds

AT = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)


def _decision(decision_id: str, *basis: dict[str, Any], space: str = "s") -> StateObserved:
    return StateObserved(
        space=space,
        version=1,
        decision_id=decision_id,
        changes=(
            StateChangeObserved(
                key=f"decisions/{decision_id}", value={"basis": list(basis)}, updated_at=AT
            ),
        ),
    )


def _hold(pair: str, level: str) -> dict[str, Any]:
    return {"kind": "flow_hold", "ref": pair, "note": level}


def test_holds_are_counted_by_pair_and_answer() -> None:
    holds = FlowHolds()
    holds.observe(_decision("d1", _hold("health/calendar", "ask"), {"kind": "unmet", "ref": "x"}))
    holds.observe(_decision("d2", _hold("health/calendar", "deny"), _hold("personal/mail", "ask")))
    holds.observe(_decision("d3", _hold("health/calendar", "ask"), space="other"))
    assert holds.snapshot("s") == {
        "total": 3,
        "ask": 2,
        "deny": 1,
        "limited": 0,
        "pairs": [
            {"label": "health", "target": "calendar", "ask": 1, "deny": 1, "limited": 0},
            {"label": "personal", "target": "mail", "ask": 1, "deny": 0, "limited": 0},
        ],
    }
    assert holds.snapshot("other")["total"] == 1
    assert holds.snapshot("empty") == {
        "total": 0,
        "ask": 0,
        "deny": 0,
        "limited": 0,
        "pairs": [],
    }


def test_a_limited_clearance_that_could_not_reduce_is_counted() -> None:
    """ADR-0033 decision 9: a command a ``limited`` pair could not reduce is a hold like any
    other, named by the owner's answer so the over-block can be seen."""
    holds = FlowHolds()
    holds.observe(_decision("d1", _hold("health/calendar", "limited")))
    assert holds.snapshot("s") == {
        "total": 1,
        "ask": 0,
        "deny": 0,
        "limited": 1,
        "pairs": [{"label": "health", "target": "calendar", "ask": 0, "deny": 0, "limited": 1}],
    }


def test_a_decision_is_counted_once_and_malformed_refs_are_skipped() -> None:
    holds = FlowHolds()
    holds.observe(_decision("d1", _hold("health/calendar", "ask")))
    holds.observe(_decision("d1", _hold("health/calendar", "ask")))
    holds.observe(_decision("d2", _hold("health", "ask"), _hold("health/calendar", "full")))
    assert holds.snapshot("s")["total"] == 1
