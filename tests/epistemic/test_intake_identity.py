"""Intake keeps or drops a model observation by its category's identity fields (rehearsal 3).

A model-proposed observation that lacks an identity field used to raise ``KeyError`` deep in the
memory kernel and fail the whole trigger (25 triggers in rehearsal 3). An event ``episode`` now
gets its ``source``/``occurrence_id`` from the event it came from; anything else is dropped with
the reason.
"""

from typing import Any

from pydantic import TypeAdapter

from ppma.epistemic._pipeline_intake import _valid_operations
from ppma.memory.operations import MemoryOperation

_OPERATION: TypeAdapter[MemoryOperation] = TypeAdapter(MemoryOperation)
NOW = "2026-10-13T06:00:00+00:00"


def _observe(category: str, data: dict[str, Any]) -> MemoryOperation:
    return _OPERATION.validate_python(
        {
            "op": "observe",
            "provenance": {"at": NOW},
            "observation": {
                "category": category,
                "claim": {"text": "x", "data": data},
                "source": {"app": "workout", "event_id": "e-7"},
                "observed_at": NOW,
                "origin": "app_fact",
            },
        }
    )


def test_an_event_episode_gets_its_identity_from_the_event() -> None:
    kept, dropped = _valid_operations([_observe("episode", {"type": "run"})], [])

    assert dropped == []
    data = kept[0].observation.claim.data  # type: ignore[union-attr]
    assert data["source"] == "workout"
    assert data["occurrence_id"] == "e-7"
    assert data["type"] == "run"


def test_a_complete_episode_is_unchanged() -> None:
    complete = {"source": "notes", "occurrence_id": "e-1", "type": "page"}
    kept, dropped = _valid_operations([_observe("episode", complete)], [])

    assert dropped == []
    assert dict(kept[0].observation.claim.data) == complete  # type: ignore[union-attr]


def test_another_category_missing_an_identity_field_is_dropped_with_the_reason() -> None:
    goal = {"owner": "user", "goal_id": "g-1"}  # goal identity is owner, source, goal_id
    kept, dropped = _valid_operations([_observe("goal", goal)], [])

    assert kept == ()
    assert dropped == ["dropped observe: goal lacks identity field(s) source"]
