"""Tests for the flow-policy models and routes (docs/contract.md §6a, ADR-0033)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.flow import (
    Clearance,
    ClearanceLevel,
    ClearanceRequest,
    FlowPolicy,
    LabelRequest,
    LabelSetting,
    PendingFlow,
    Sensitivity,
)
from ppma_contracts.http import ROUTES_BY_ID
from ppma_contracts.manifest import EventTypeDecl

_AT = datetime(2026, 10, 17, tzinfo=UTC)


def test_an_event_type_is_unlabelled_unless_it_says_so() -> None:
    plain = EventTypeDecl(type="diet.meal_logged", description="A meal.", payload_schema={})
    labelled = EventTypeDecl.model_validate(
        {
            "type": "diet.meal_logged",
            "description": "A meal.",
            "payload_schema": {},
            "sensitivity": "health",
        }
    )
    assert plain.sensitivity is None
    assert labelled.sensitivity is Sensitivity.HEALTH


def test_an_unknown_label_is_rejected() -> None:
    with pytest.raises(ValidationError):
        EventTypeDecl.model_validate(
            {"type": "a.b", "description": "x", "payload_schema": {}, "sensitivity": "secret"}
        )


def test_clearance_levels_and_round_trip() -> None:
    # ``limited`` is the additive value ADR-0024 allows (#446): a reader that does not know it
    # reads it as ``ask``, so a client never widens a clearance by falling back to ``full``.
    assert {level.value for level in ClearanceLevel} == {"ask", "full", "deny", "limited"}
    clearance = Clearance(label="health", target="calendar", level="limited", set_at=_AT)
    assert Clearance.model_validate_json(clearance.model_dump_json()) == clearance
    assert ClearanceRequest.model_validate({"level": "deny"}).level is ClearanceLevel.DENY
    assert ClearanceRequest.model_validate({"level": "limited"}).level is (ClearanceLevel.LIMITED)
    with pytest.raises(ValidationError):
        Clearance(label="health", target="Calendar", level="full", set_at=_AT)


def test_unknown_level_reads_as_ask(caplog: pytest.LogCaptureFixture) -> None:
    """ADR-0024: a level this reader does not know reads as undecided, so commands are held
    (a fallback to ``full`` would widen a clearance), and it is logged (#446 F7)."""
    with caplog.at_level("WARNING", logger="ppma_contracts.flow"):
        clearance = Clearance.model_validate(
            {"label": "health", "target": "calendar", "level": "summary_only", "set_at": _AT}
        )
    assert clearance.level is ClearanceLevel.ASK
    assert "summary_only" in caplog.text
    # Only a well-formed value falls back: wrong case, punctuation and non-strings still fail.
    for level in ("Summary_only", "", "summary-only", 3, None):
        with pytest.raises(ValidationError):
            Clearance.model_validate(
                {"label": "health", "target": "calendar", "level": level, "set_at": _AT}
            )


def test_flow_policy_lists_default_empty() -> None:
    policy = FlowPolicy(space="me")
    assert (policy.clearances, policy.labels, policy.pending) == ([], [], [])
    pending = PendingFlow(
        label="health",
        target="calendar",
        first_held_at=_AT,
        last_held_at=_AT,
        held=2,
        example="calendar.add_block",
    )
    with pytest.raises(ValidationError):
        PendingFlow.model_validate(pending.model_dump() | {"held": 0})
    setting = LabelSetting(type="diet.meal_logged", sensitivity="health", set_at=_AT)
    assert LabelRequest(sensitivity="general").sensitivity is Sensitivity.GENERAL
    assert setting.sensitivity is Sensitivity.HEALTH


def test_flow_routes_are_owner_routes() -> None:
    read = ROUTES_BY_ID["get_flow_policy"]
    clear = ROUTES_BY_ID["set_clearance"]
    label = ROUTES_BY_ID["set_flow_label"]
    assert (read.method, read.response_model) == ("GET", FlowPolicy)
    assert (clear.method, clear.request_model, clear.response_model) == (
        "PUT",
        ClearanceRequest,
        Clearance,
    )
    assert clear.path == "/v0/spaces/{space}/flow/clearances/{label}/{target}"
    assert (label.method, label.request_model, label.response_model) == (
        "PUT",
        LabelRequest,
        LabelSetting,
    )
    assert all(403 in route.errors for route in (read, clear, label))
