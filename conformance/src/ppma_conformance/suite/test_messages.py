"""Message ingestion (docs/contract.md §8)."""

from ppma_conformance.builders import TOUCH_TOOL, make_command, make_event
from ppma_conformance.client import ConformanceClient
from ppma_contracts.envelope import Source
from ppma_contracts.errors import (
    COMMANDS_NOT_ACCEPTED,
    SPACE_MISMATCH,
    VALIDATION,
    ErrorResponse,
)
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.standard import COMMAND_OUTCOME, PPMA_MEMORY_UPDATED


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


def test_event_with_boolean_confidence_is_rejected(client: ConformanceClient, space: str) -> None:
    valid = make_event(space, "conformance.note_one")
    bad = make_event(space, "conformance.note_two").model_dump(mode="json")
    bad["confidence"] = True
    response = client.post_messages(space, {"messages": [valid.model_dump(mode="json"), bad]})
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id]


def test_command_outcome_without_causation_id_is_rejected(
    client: ConformanceClient, space: str
) -> None:
    valid = make_event(space, "conformance.note_one")
    outcome = make_event(space, COMMAND_OUTCOME, payload={"status": "executed", "path": "auto"})
    response = client.post_messages(space, MessageBatch(messages=[valid, outcome]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION
    assert outcome.id in error.ids

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id]


def test_ppma_source_is_rejected(client: ConformanceClient, space: str) -> None:
    valid = make_event(space, "conformance.note_one")
    bad = make_event(space, "conformance.note_two", source=Source(app="ppma", app_version="0.0.0"))
    response = client.post_messages(space, MessageBatch(messages=[valid, bad]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION
    assert bad.id in error.ids

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id]


def test_app_sent_reserved_ppma_type_is_rejected(client: ConformanceClient, space: str) -> None:
    valid = make_event(space, "conformance.note_one")
    bad = make_event(space, PPMA_MEMORY_UPDATED, payload={"view": "about_me", "version": 1})
    response = client.post_messages(space, MessageBatch(messages=[valid, bad]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION
    assert bad.id in error.ids

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id]


def test_dismissed_outcome_with_causation_id_is_accepted(
    client: ConformanceClient, space: str
) -> None:
    outcome = make_event(
        space,
        COMMAND_OUTCOME,
        payload={"status": "dismissed", "path": "asked"},
        causation_id=new_ulid(),
    )
    response = client.post_messages(space, MessageBatch(messages=[outcome]))
    assert response.status_code == 202
    result = IngestResult.model_validate_json(response.text)
    assert set(result.accepted) == {outcome.id}
    assert result.duplicates == []
