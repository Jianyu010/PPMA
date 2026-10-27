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


def _assert_rejects_and_records_nothing(
    client: ConformanceClient, space: str, bad: dict[str, object], name: str
) -> None:
    """A batch with one bad message is a 422 and records not even its good message."""
    valid = make_event(space, "conformance.note_one")
    response = client.post_messages(space, {"messages": [valid.model_dump(mode="json"), bad]})
    assert response.status_code == 422, f"{name}: expected 422, got {response.status_code}"
    assert ErrorResponse.model_validate_json(response.text).error == VALIDATION, name

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202, name
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id], name


def _outcome(space: str, **payload: object) -> dict[str, object]:
    return make_event(
        space, COMMAND_OUTCOME, payload=dict(payload), causation_id=new_ulid()
    ).model_dump(mode="json")


def test_modified_args_go_with_modified_only(client: ConformanceClient, space: str) -> None:
    bad = {
        "modified without modified_args": _outcome(space, status="modified", path="asked"),
        "modified_args without modified": _outcome(
            space, status="executed", path="asked", modified_args={"title": "x"}
        ),
        "dismissed on the auto path": _outcome(space, status="dismissed", path="auto"),
    }
    for name, outcome in bad.items():
        _assert_rejects_and_records_nothing(client, space, outcome, name)

    good = make_event(
        space,
        COMMAND_OUTCOME,
        payload={"status": "modified", "path": "asked", "modified_args": {"title": "x"}},
        causation_id=new_ulid(),
    )
    response = client.post_messages(space, MessageBatch(messages=[good]))
    assert response.status_code == 202, response.text
    assert IngestResult.model_validate_json(response.text).accepted == [good.id]


def test_an_unknown_reserved_type_is_rejected(client: ConformanceClient, space: str) -> None:
    bad = make_event(space, "user.foo", payload={"text": "hi"}).model_dump(mode="json")
    _assert_rejects_and_records_nothing(client, space, bad, "user.foo")


def test_a_batch_over_100_messages_is_rejected(client: ConformanceClient, space: str) -> None:
    events = [make_event(space, "conformance.note_one").model_dump(mode="json") for _ in range(101)]
    response = client.post_messages(space, {"messages": events})
    assert response.status_code == 422, response.text
    assert ErrorResponse.model_validate_json(response.text).error == VALIDATION

    hundred = [make_event(space, "conformance.note_one") for _ in range(100)]
    response = client.post_messages(space, MessageBatch(messages=hundred))
    assert response.status_code == 202, response.text
    assert len(IngestResult.model_validate_json(response.text).accepted) == 100


def test_a_malformed_message_in_a_mixed_batch_records_nothing(
    client: ConformanceClient, space: str
) -> None:
    bad = make_event(space, "conformance.note_two").model_dump(mode="json")
    del bad["occurred_at"]
    _assert_rejects_and_records_nothing(client, space, bad, "missing occurred_at")


def test_a_duplicate_id_inside_one_batch_is_recorded_once(
    client: ConformanceClient, space: str
) -> None:
    event = make_event(space, "conformance.note_one")
    response = client.post_messages(space, MessageBatch(messages=[event, event]))
    assert response.status_code == 202, response.text
    result = IngestResult.model_validate_json(response.text)
    assert result.accepted == [event.id]
    assert result.duplicates == [event.id]


def test_envelope_rules_are_enforced(client: ConformanceClient, space: str) -> None:
    def bad_event(**fields: object) -> dict[str, object]:
        body = make_event(space, "conformance.note_two").model_dump(mode="json")
        body.update(fields)
        return body

    cases = {
        "naive occurred_at": bad_event(occurred_at="2026-10-26T09:00:00"),
        "bad ULID": bad_event(id="not-a-ulid"),
        "event with expires_at": bad_event(expires_at="2026-10-26T10:00:00Z"),
        "uppercase source.app": bad_event(source={"app": "Conformance", "app_version": "0.1.0"}),
        "underscored source.app": bad_event(source={"app": "conf_ormance", "app_version": "0.1.0"}),
    }
    for name, bad in cases.items():
        _assert_rejects_and_records_nothing(client, space, bad, name)


def test_a_command_expiring_at_or_before_it_occurred_is_malformed(
    client: ConformanceClient, space: str
) -> None:
    # expires_at is command-only and /messages refuses every command, so the ordering rule shows
    # in the code: a well-formed command is ``commands_not_accepted``, a malformed one a
    # ``validation_error``.
    occurred = "2026-10-26T09:00:00Z"
    command = make_command(space, TOUCH_TOOL, target="conformance").model_dump(mode="json")
    well_formed = client.post_messages(space, {"messages": [command]})
    assert well_formed.status_code == 422, well_formed.text
    assert ErrorResponse.model_validate_json(well_formed.text).error == COMMANDS_NOT_ACCEPTED

    for name, expires in (("at", occurred), ("before", "2026-10-26T08:00:00Z")):
        bad = {**command, "occurred_at": occurred, "expires_at": expires}
        response = client.post_messages(space, {"messages": [bad]})
        assert response.status_code == 422, f"expires_at {name} occurred_at: {response.text}"
        error = ErrorResponse.model_validate_json(response.text).error
        assert error == VALIDATION, f"expires_at {name} occurred_at: {error}"
