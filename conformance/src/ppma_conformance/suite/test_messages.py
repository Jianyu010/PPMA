"""Message ingestion (docs/contract.md §8)."""

from ppma_conformance.builders import TOUCH_TOOL, make_command, make_event
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import (
    COMMANDS_NOT_ACCEPTED,
    SPACE_MISMATCH,
    VALIDATION,
    ErrorResponse,
)
from ppma_contracts.ingest import IngestResult, MessageBatch


def test_batch_of_three_events(client: ConformanceClient, space: str) -> None:
    events = [
        make_event(space, "conformance.note_one"),
        make_event(space, "conformance.note_two"),
        make_event(space, "conformance.note_three"),
    ]
    response = client.post_messages(space, MessageBatch(messages=events))
    assert response.status_code == 202
    result = IngestResult.model_validate_json(response.text)
    assert set(result.accepted) == {event.id for event in events}
    assert result.duplicates == []


def test_repost_is_deduped(client: ConformanceClient, space: str) -> None:
    events = [make_event(space, "conformance.note_one"), make_event(space, "conformance.note_two")]
    batch = MessageBatch(messages=events)
    first = client.post_messages(space, batch)
    assert first.status_code == 202
    second = client.post_messages(space, batch)
    assert second.status_code == 202
    result = IngestResult.model_validate_json(second.text)
    assert result.accepted == []
    assert set(result.duplicates) == {event.id for event in events}


def test_batch_with_command_is_rejected(client: ConformanceClient, space: str) -> None:
    event = make_event(space, "conformance.note_one")
    command = make_command(space, TOUCH_TOOL, target="conformance")
    response = client.post_messages(space, MessageBatch(messages=[event, command]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == COMMANDS_NOT_ACCEPTED

    follow_up = client.post_messages(space, MessageBatch(messages=[event]))
    assert follow_up.status_code == 202
    result = IngestResult.model_validate_json(follow_up.text)
    assert set(result.accepted) == {event.id}
    assert result.duplicates == []


def test_space_mismatch(client: ConformanceClient, space: str) -> None:
    event = make_event("other-space", "conformance.note_one")
    response = client.post_messages(space, MessageBatch(messages=[event]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == SPACE_MISMATCH


def test_empty_batch_is_rejected(client: ConformanceClient, space: str) -> None:
    response = client.post_messages(space, {"messages": []})
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION


def test_event_carrying_confidence_is_rejected(client: ConformanceClient, space: str) -> None:
    event = make_event(space, "conformance.note_one").model_dump(mode="json")
    event["confidence"] = 0.5
    response = client.post_messages(space, {"messages": [event]})
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION


def test_unknown_type_is_accepted(client: ConformanceClient, space: str) -> None:
    event = make_event(space, "conformance.something_happened")
    response = client.post_messages(space, MessageBatch(messages=[event]))
    assert response.status_code == 202
    result = IngestResult.model_validate_json(response.text)
    assert set(result.accepted) == {event.id}
