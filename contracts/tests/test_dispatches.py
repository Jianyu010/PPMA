"""Tests for dispatch status models (docs/contract.md §8)."""

from datetime import datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView

DISPATCH_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M0"

VALID_DISPATCH = {
    "dispatch_id": DISPATCH_ID,
    "status": "running",
    "title": "Explore midterm prep",
    "created_at": "2026-10-09T00:00:00Z",
    "updated_at": "2026-10-09T01:00:00Z",
    "progress": 0.5,
}


def test_dispatch_view_round_trips() -> None:
    view = DispatchView.model_validate(VALID_DISPATCH)
    assert DispatchView.model_validate_json(view.model_dump_json()) == view


def test_dispatch_view_defaults_are_optional() -> None:
    view = DispatchView(
        dispatch_id=DISPATCH_ID,
        status="queued",
        title="t",
        created_at="2026-10-09T00:00:00Z",
        updated_at="2026-10-09T00:00:00Z",
    )
    assert view.progress is None
    assert view.summary is None
    assert view.decision_id is None
    assert view.correlation_id is None


def test_dispatch_view_requires_a_ulid_dispatch_id() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "dispatch_id": "dispatch-1"})


def test_dispatch_view_requires_a_ulid_decision_id() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "decision_id": "d-1"})


def test_progress_is_bounded() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "progress": 1.5})


def test_title_must_be_non_empty() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "title": ""})


def test_naive_created_at_is_rejected() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "created_at": datetime(2026, 10, 9)})


def test_unknown_status_is_rejected() -> None:
    with pytest.raises(ValidationError):
        DispatchView.model_validate({**VALID_DISPATCH, "status": "paused"})


def test_dispatch_list_defaults_to_empty() -> None:
    assert DispatchList().dispatches == []


def test_dispatch_list_round_trips() -> None:
    listing = DispatchList(dispatches=[DispatchView.model_validate(VALID_DISPATCH)])
    assert DispatchList.model_validate_json(listing.model_dump_json()) == listing


def test_dispatch_status_values_match_contract() -> None:
    assert [s.value for s in DispatchStatus] == [
        "queued",
        "running",
        "reviewing",
        "completed",
        "failed",
        "cancelled",
    ]
