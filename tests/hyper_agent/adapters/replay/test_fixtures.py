"""Human-authored fixture selectors are readable, deterministic and fail closed."""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.models.replay import ReplayDecider
from ppma.hyper_agent.adapters.replay.cassette import ReplayConflict, ReplayMiss
from ppma.hyper_agent.adapters.replay.fixtures import (
    FixtureFile,
    FixtureStore,
    fixture_request,
    matches,
)
from ppma.hyper_agent.ports import DecideRequest


def fixture(id_: str = "s1.third-meal") -> dict[str, Any]:
    return {
        "id": id_,
        "beat": "s1/third-meal",
        "port": "decide",
        "task": "command.correctness",
        "trigger": {"type": "diet.meal_logged"},
        "inputs": {"over_target_count_this_week": 3},
        "response": {
            "value": "yes",
            "probabilities": {"yes": 0.97, "no": 0.03},
            "calibrated": True,
            "provenance": {
                "adapter": "fixture:health-suite",
                "model": "hand-written",
                "at": "2026-10-13T12:40:00Z",
            },
        },
    }


def store(tmp_path: Path, *records: dict[str, Any]) -> FixtureStore:
    document = FixtureFile.model_validate({"version": 1, "fixtures": records})
    path = tmp_path / "fixtures.json"
    path.write_text(document.model_dump_json(indent=2), encoding="utf-8")
    return FixtureStore.open(path)


def key(count: int = 3) -> str:
    return fixture_request(
        task="command.correctness",
        trigger={"type": "diet.meal_logged", "source_app": "diet"},
        inputs={"over_target_count_this_week": count},
    )


def test_handwritten_fixture_needs_no_hash_and_changed_input_misses(tmp_path: Path) -> None:
    loaded = store(tmp_path, fixture())
    record = loaded.get("decide", key())
    assert record is not None
    assert record.key == "s1.third-meal"
    with pytest.raises(ReplayMiss):
        loaded.get("decide", key(2))


def test_ambiguous_match_fails_instead_of_selecting_first_beat(tmp_path: Path) -> None:
    loaded = store(tmp_path, fixture(), fixture("s1.other-beat"))
    with pytest.raises(ReplayConflict, match="ambiguous"):
        loaded.get("decide", key())


def test_subset_objects_exact_arrays_and_boolean_types() -> None:
    assert matches({"a": 1}, {"a": 1, "b": 2})
    assert not matches([1], [1, 2])
    assert not matches(True, 1)


@pytest.mark.anyio
async def test_existing_port_wrapper_preserves_calibration(tmp_path: Path) -> None:
    adapter = ReplayDecider(store(tmp_path, fixture()), key=lambda request: key())
    result = await adapter.decide(
        DecideRequest("state", "correct?", ("yes", "no"), "command.correctness")
    )
    assert result.calibrated is True
    assert result.probabilities["yes"] == 0.97
    assert result.provenance.adapter == "replay:fixture:health-suite"


def test_response_templates_bind_real_inputs_without_authored_take_ids(tmp_path: Path) -> None:
    record = {
        "id": "s1.goal",
        "beat": "s1/history",
        "port": "extract",
        "task": "memory.interpret",
        "schema_name": "IntakePlan",
        "trigger": {"type": "health.goal_set"},
        "inputs": {},
        "response": {
            "value": {
                "actual_id": "${inputs.event.payload.goal_id}",
                "actual_payload": "${inputs.event.payload}",
            },
            "confidence": None,
            "calibrated": False,
            "provenance": {"adapter": "fixture:health-suite", "at": "2026-10-11T00:00:00Z"},
        },
    }
    loaded = store(tmp_path, record)
    key_ = fixture_request(
        task="memory.interpret",
        trigger={"type": "health.goal_set"},
        inputs={"event": {"payload": {"goal_id": "current-take-id", "target": 70}}},
    )
    matched = loaded.get("extract", key_)
    from ppma.hyper_agent.adapters.replay.cassette import ExtractRecord

    assert isinstance(matched, ExtractRecord)
    assert matched.response.value == {
        "actual_id": "current-take-id",
        "actual_payload": {"goal_id": "current-take-id", "target": 70},
    }


def test_epoch_relative_selector_and_response_shift_together(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from ppma.hyper_agent.adapters.replay.cassette import DecideRecord

    authored = fixture()
    authored["scenario"] = "s2"
    authored["beat"] = "wake"
    authored["inputs"] = {"clock": "@today+P2DT7H"}
    authored["response"]["provenance"]["at"] = "@today+P2DT7H"
    loaded = store(tmp_path, authored)
    for epoch in [datetime(2026, 10, 13, tzinfo=UTC), datetime(2026, 10, 20, tzinfo=UTC)]:
        current = epoch + timedelta(days=2, hours=7)
        request = fixture_request(
            task="command.correctness",
            trigger={"type": "diet.meal_logged"},
            inputs={"clock": current.isoformat()},
            epoch=epoch,
            scenario="s2",
            beat="wake",
        )
        matched = loaded.get("decide", request)
        assert isinstance(matched, DecideRecord)
        assert matched.response.provenance.at == current


def test_date_only_relative_fixture_also_requires_an_explicit_epoch(tmp_path: Path) -> None:
    from ppma.hyper_agent.adapters.replay.cassette import CassetteError

    authored = fixture()
    authored["inputs"] = {"due": "@date(today+P1D)"}
    loaded = store(tmp_path, authored)
    # Without an epoch the selector would silently resolve against 1970-01-01.
    request = fixture_request(
        task="command.correctness",
        trigger={"type": "diet.meal_logged"},
        inputs={"due": "1970-01-02"},
    )
    with pytest.raises(CassetteError, match="explicit epoch"):
        loaded.get("decide", request)
