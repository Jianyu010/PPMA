"""The health review brief is a sentence over the app's observations, never a raw dict."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.demo import DemoHarness
from ppma.hyper_agent.adapters.models.demo.attention import attention_actions
from ppma.hyper_agent.ports import Budget, ContextItem, DispatchEnvelope

ANOMALY = {
    "event_id": "a1",
    "type": "health.anomaly_detected",
    "occurred_at": "2026-10-22T02:14:00+00:00",
    "payload": {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
}
HRV = {
    "event_id": "v1",
    "type": "health.vitals_recorded",
    "occurred_at": "2026-10-22T02:16:00+00:00",
    "payload": {
        "kind": "hrv",
        "values": [
            {"measured_at": "2026-10-22T02:12:00Z", "value": 50},
            {"measured_at": "2026-10-22T02:14:00Z", "value": 70},
            {"measured_at": "2026-10-22T02:16:00Z", "value": 52},
        ],
    },
}
RESTING = {
    "event_id": "v0",
    "type": "health.vitals_recorded",
    "occurred_at": "2026-10-13T06:40:00+00:00",
    "payload": {
        "kind": "heart_rate",
        "values": [
            {"measured_at": "2026-10-13T06:30:00Z", "value": 62.6},
            {"measured_at": "2026-10-13T06:35:00Z", "value": 63.1},
        ],
    },
}


def review_dispatch(
    vitals: list[dict[str, Any]] | None = None,
    *,
    reviewed_refs: list[str] | None = None,
    reviewed_status: str = "completed",
    clock: str = "2026-10-22T10:00:00+00:00",
) -> dict[str, Any]:
    records: list[dict[str, Any]] = [
        {"key": "commands/ask", "value": {"command_id": "ask", "effect_key": "watch:a1:ask"}}
    ]
    if reviewed_refs is not None:
        records.append(
            {
                "key": "dispatches/d0",
                "value": {
                    "effect_key": "watch:a1:review:0",
                    "status": reviewed_status,
                    "context": [{"ref": ref, "content": "{}"} for ref in reviewed_refs],
                },
            }
        )
    context: dict[str, Any] = {
        "clock": clock,
        "memory": [],
        "hubs": [],
        "state_records": records,
    }
    history: dict[str, list[dict[str, Any]]] = {
        "health.anomaly_detected": [ANOMALY],
        "health.vitals_recorded": [RESTING, HRV] if vitals is None else vitals,
        "command.outcome": [
            {"causation_id": "ask", "payload": {"status": "expired", "path": "asked"}}
        ],
    }
    dispatch, _ = attention_actions(
        context, lambda *args, **kwargs: None, lambda kind: history.get(kind, []), lambda: None
    )
    assert dispatch is not None
    return dispatch


@pytest.mark.anyio
async def test_the_review_brief_is_a_sentence_over_the_reported_data() -> None:
    dispatch = review_dispatch()
    assert all(not item["content"].startswith("{'") for item in dispatch["context"])
    envelope = DispatchEnvelope(
        dispatch_id="d1",
        goal=dispatch["goal"],
        completion_criteria=(),
        context=tuple(ContextItem(item["ref"], item["content"]) for item in dispatch["context"]),
        tool_scope=(),
        budget=Budget(60),
        deadline=None,
        stop_conditions=(),
        workspace=Path("."),
    )
    result = await DemoHarness(clock=lambda: datetime(2026, 10, 22, 10, tzinfo=UTC)).run(envelope)
    first, rest = result.report.split("\n", 1)
    assert first == "8 h since the episode, 3 readings: no further episodes; resting HR 63."
    assert "talk to a doctor" in rest.lower()
    assert "{" not in result.report
    json.dumps(result.report)


def brief_flag(dispatch: dict[str, Any]) -> str:
    return str(next(item["content"] for item in dispatch["context"] if item["ref"] == "brief"))


REVIEWED = ["watch", "a1", "v1", "v0"]
LATER = "2026-10-22T22:00:00+00:00"


def test_a_recheck_whose_findings_did_not_change_is_quiet() -> None:
    dispatch = review_dispatch(reviewed_refs=REVIEWED, clock=LATER)
    assert brief_flag(dispatch) == "quiet"


def test_a_failed_earlier_review_does_not_suppress_the_next_recheck() -> None:
    dispatch = review_dispatch(reviewed_refs=REVIEWED, reviewed_status="failed", clock=LATER)
    assert brief_flag(dispatch) == "deliver"


def test_a_new_observation_makes_the_recheck_deliver_again() -> None:
    new = {
        **HRV,
        "event_id": "v9",
        "occurred_at": "2026-10-22T09:00:00+00:00",
        "payload": {
            "kind": "hrv",
            "values": [{"measured_at": "2026-10-22T08:55:00Z", "value": 55}],
        },
    }
    dispatch = review_dispatch([RESTING, HRV, new], reviewed_refs=REVIEWED, clock=LATER)
    assert brief_flag(dispatch) == "deliver"


@pytest.mark.anyio
async def test_a_quiet_recheck_reports_nothing() -> None:
    dispatch = review_dispatch(reviewed_refs=REVIEWED, clock=LATER)
    envelope = DispatchEnvelope(
        dispatch_id="d1",
        goal=dispatch["goal"],
        completion_criteria=(),
        context=tuple(ContextItem(item["ref"], item["content"]) for item in dispatch["context"]),
        tool_scope=(),
        budget=Budget(60),
        deadline=None,
        stop_conditions=(),
        workspace=Path("."),
    )
    result = await DemoHarness(clock=lambda: datetime(2026, 10, 22, 10, tzinfo=UTC)).run(envelope)
    assert result.report == ""


def test_a_heart_rate_recorded_after_the_episode_is_reviewed_once() -> None:
    latest = {
        **RESTING,
        "event_id": "v2",
        "occurred_at": "2026-10-22T06:00:00+00:00",
        "payload": {
            "kind": "heart_rate",
            "values": [{"measured_at": "2026-10-22T05:55:00Z", "value": 61.0}],
        },
    }
    refs = [item["ref"] for item in review_dispatch([RESTING, HRV, latest])["context"]]
    assert refs.count("v2") == 1
    assert len(refs) == len(set(refs))
