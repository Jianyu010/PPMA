"""Tests for the message envelope (docs/contract.md §3)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ppma_contracts.envelope import Kind, Message

DECISION_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M0"

VALID_COMMAND = {
    "kind": "command",
    "target": "notes",
    "confidence": 0.8,
    "rationale": "midterm is soon",
    "decision_id": DECISION_ID,
    "expires_at": "2026-10-10T00:00:00Z",
    "type": "ui.notify",
    "payload": {"title": "Hi", "body": "there"},
}


def test_event_is_valid_by_default(make_message: Callable[..., Message]) -> None:
    message = make_message()
    assert message.is_event
    assert not message.is_command
    assert message.target is None


def test_command_without_confidence_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(kind="command", target="notes", rationale="r", decision_id=DECISION_ID)


def test_command_without_target_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(kind="command", confidence=0.8, rationale="r", decision_id=DECISION_ID)


def test_command_without_expires_at_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError, match="expires_at"):
        make_message(
            kind="command",
            target="notes",
            confidence=0.8,
            rationale="r",
            decision_id=DECISION_ID,
        )


def test_command_missing_fields_lists_every_one(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError, match="target, confidence"):
        make_message(kind="command", rationale="r", decision_id=DECISION_ID)


def test_event_with_confidence_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(confidence=0.5)


def test_event_with_rationale_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(rationale="why")


def test_event_with_decision_id_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(decision_id=DECISION_ID)


def test_event_with_expires_at_fails(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(expires_at="2026-10-10T00:00:00Z")


def test_command_with_target_is_allowed(make_message: Callable[..., Message]) -> None:
    message = make_message(**VALID_COMMAND)
    assert message.is_command
    assert message.target == "notes"


def test_event_with_target_is_allowed(make_message: Callable[..., Message]) -> None:
    message = make_message(target="notes")
    assert message.is_event
    assert message.target == "notes"


def test_naive_occurred_at_is_rejected(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(occurred_at=datetime(2026, 10, 9))


def test_non_utc_offset_is_normalized_to_utc(make_message: Callable[..., Message]) -> None:
    plus8 = timezone(timedelta(hours=8))
    message = make_message(occurred_at=datetime(2026, 10, 9, 8, tzinfo=plus8))
    assert message.occurred_at == datetime(2026, 10, 9, 0, tzinfo=UTC)


def test_unknown_top_level_fields_are_ignored(make_message: Callable[..., Message]) -> None:
    message = make_message(future_field=123, another="x")
    assert not hasattr(message, "future_field")
    assert not hasattr(message, "another")


def test_expires_at_must_be_after_occurred_at(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(**{**VALID_COMMAND, "expires_at": "2026-10-09T00:00:00Z"})


def test_expires_at_after_occurred_at_is_allowed(make_message: Callable[..., Message]) -> None:
    message = make_message(**{**VALID_COMMAND, "expires_at": "2026-10-10T00:00:00Z"})
    assert message.expires_at == datetime(2026, 10, 10, tzinfo=UTC)


def test_event_round_trips_through_json(make_message: Callable[..., Message]) -> None:
    message = make_message()
    assert Message.model_validate_json(message.model_dump_json()) == message


def test_command_round_trips_through_json(make_message: Callable[..., Message]) -> None:
    message = make_message(**VALID_COMMAND)
    assert Message.model_validate_json(message.model_dump_json()) == message


def test_kind_values_match_contract() -> None:
    assert Kind.EVENT.value == "event"
    assert Kind.COMMAND.value == "command"


def test_message_rejects_id_starting_above_seven(make_message: Callable[..., Message]) -> None:
    with pytest.raises(ValidationError):
        make_message(id="81J9Q0GRYV4F8E6PXZB6H0X9M0")
