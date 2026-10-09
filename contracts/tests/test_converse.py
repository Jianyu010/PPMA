"""Tests for the converse request and streamed frames (docs/contract.md §8)."""

import pytest
from pydantic import ValidationError

from ppma_contracts.converse import (
    CONVERSE_FRAME_ADAPTER,
    ConverseDelta,
    ConverseDone,
    ConverseError,
    ConverseRequest,
)

DECISION_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M0"


def test_converse_request_round_trips() -> None:
    request = ConverseRequest(app="notes", text="explore this idea")
    assert ConverseRequest.model_validate_json(request.model_dump_json()) == request


def test_converse_request_correlation_id_continues_thread() -> None:
    request = ConverseRequest(app="notes", text="and then?", correlation_id="corr-1")
    assert request.correlation_id == "corr-1"


def test_converse_request_requires_non_empty_text() -> None:
    with pytest.raises(ValidationError):
        ConverseRequest(app="notes", text="")


def test_adapter_discriminates_delta() -> None:
    frame = CONVERSE_FRAME_ADAPTER.validate_json('{"type": "converse.delta", "text": "hi"}')
    assert isinstance(frame, ConverseDelta)
    assert frame.text == "hi"


def test_adapter_discriminates_done() -> None:
    frame = CONVERSE_FRAME_ADAPTER.validate_json(
        f'{{"type": "converse.done", "decision_id": "{DECISION_ID}"}}'
    )
    assert isinstance(frame, ConverseDone)
    assert frame.decision_id == DECISION_ID


def test_adapter_discriminates_error() -> None:
    frame = CONVERSE_FRAME_ADAPTER.validate_json('{"type": "converse.error", "detail": "boom"}')
    assert isinstance(frame, ConverseError)
    assert frame.detail == "boom"


def test_adapter_rejects_unknown_frame_type() -> None:
    with pytest.raises(ValidationError):
        CONVERSE_FRAME_ADAPTER.validate_json('{"type": "converse.other", "x": 1}')


def test_frame_type_defaults_when_omitted() -> None:
    assert ConverseDelta(text="hi").type == "converse.delta"
    assert ConverseDone(decision_id=DECISION_ID).type == "converse.done"
    assert ConverseError(detail="boom").type == "converse.error"


def test_frame_without_type_round_trips_through_adapter() -> None:
    frame = ConverseDelta(text="hi")
    reloaded = CONVERSE_FRAME_ADAPTER.validate_json(frame.model_dump_json())
    assert reloaded == frame


def test_frames_round_trip_through_adapter() -> None:
    for frame in (
        ConverseDelta(type="converse.delta", text="hi"),
        ConverseDone(type="converse.done", decision_id=DECISION_ID, correlation_id="c"),
        ConverseError(type="converse.error", detail="boom"),
    ):
        reloaded = CONVERSE_FRAME_ADAPTER.validate_json(CONVERSE_FRAME_ADAPTER.dump_json(frame))
        assert reloaded == frame
