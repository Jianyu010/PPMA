"""PPMA → app stream (docs/contract.md §8)."""

from collections.abc import Callable

import httpx
import pytest

from ppma_conformance.builders import make_event
from ppma_conformance.client import ConformanceClient
from ppma_conformance.sse import SseEvent, parse_sse
from ppma_conformance.suite._helpers import stream_messages
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.envelope import Message
from ppma_contracts.errors import VALIDATION, ErrorResponse
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, USER_CORRECTION


def _is_memory_updated(message: Message) -> bool:
    return message.type == PPMA_MEMORY_UPDATED


def _assert_sse_id(sse: SseEvent) -> None:
    assert sse.id is not None, (
        "every /stream event must carry an SSE id (the ledger cursor, contract §8); "
        "got an event without one"
    )


def _post_correction(client: ConformanceClient, space: str) -> None:
    event = make_event(space, USER_CORRECTION, payload={"text": "I prefer mornings for deep work"})
    response = client.post_messages(space, MessageBatch(messages=[event]))
    assert response.status_code == 202


def _stream(
    client: ConformanceClient,
    space: str,
    *,
    last_event_id: str | None = None,
    stop_when: Callable[[Message], bool] | None = None,
    limit: int | None = None,
) -> list[tuple[SseEvent, Message]]:
    """Collect ``(sse, message)`` pairs from one ``/stream`` connection.

    Stops early once ``stop_when`` matches a message or ``limit`` messages have arrived; a read
    timeout just ends collection, returning whatever arrived first.
    """
    delivered: list[tuple[SseEvent, Message]] = []
    try:
        with stream_messages(
            client, space, app="conformance", last_event_id=last_event_id
        ) as events:
            for sse, message in events:
                delivered.append((sse, message))
                if (stop_when is not None and stop_when(message)) or (
                    limit is not None and len(delivered) >= limit
                ):
                    break
    except httpx.TimeoutException:
        pass
    return delivered


def test_stream_serves_event_stream(client: ConformanceClient, space: str) -> None:
    with client.stream(space, app="conformance") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")


def test_stream_framing(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)
    delivered: list[tuple[SseEvent, Message]] = []
    try:
        with stream_messages(client, space, app="conformance") as events:
            for sse, message in events:
                assert sse.event == message.kind.value
                delivered.append((sse, message))
                break
    except httpx.TimeoutException:
        pass
    if not delivered:
        pytest.skip("no messages delivered on /stream within timeout")


def test_stream_without_cursor_replays_from_start(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)

    first = _stream(client, space, stop_when=_is_memory_updated)
    if not first:
        pytest.fail(
            "ppma.memory_updated not delivered when streaming without Last-Event-ID; "
            "contract §8 requires the stream to replay from the space's ledger start"
        )
    _assert_sse_id(first[0][0])

    replay = _stream(client, space, limit=1)
    if not replay:
        pytest.fail("second stream without Last-Event-ID delivered nothing within timeout")
    _assert_sse_id(replay[0][0])

    first_id = first[0][1].id
    replay_id = replay[0][1].id
    assert replay_id == first_id, (
        "a stream without Last-Event-ID did not replay from the same starting message: "
        f"{replay_id!r} != {first_id!r}"
    )


def test_stream_resume(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)
    _post_correction(client, space)

    first = _stream(client, space, limit=2)
    if len(first) < 2:
        pytest.skip("fewer than two messages delivered on /stream within timeout")

    first_cursor = first[0][0].id
    assert first_cursor is not None, (
        "the first /stream event carried no SSE id (contract §8); refusing to skip, the ledger "
        "cursor is required for resume"
    )

    second_message_id = first[1][1].id
    resumed = _stream(client, space, last_event_id=first_cursor, limit=1)
    if not resumed:
        pytest.fail(
            "resumed stream was empty despite already observing a cursor "
            f"({first_cursor!r}) and {len(first)} messages; the backend did not resume the "
            "ledger from after Last-Event-ID (contract §8)"
        )
    assert resumed[0][1].id == second_message_id, (
        "the first re-delivered message after Last-Event-ID was not the message that followed "
        f"the cursor: {resumed[0][1].id!r} != {second_message_id!r}"
    )


@pytest.mark.parametrize("cursor", ["not-a-cursor", "-1"])
def test_stream_refuses_a_malformed_cursor(
    client: ConformanceClient, space: str, cursor: str
) -> None:
    """A ``Last-Event-ID`` the stream never issued is 422, never a silent replay (contract §8)."""
    with client.stream(space, app="conformance", last_event_id=cursor) as response:
        assert response.status_code == 422, (
            f"Last-Event-ID {cursor!r} is not a stream event id; expected 422, got "
            f"{response.status_code} (a backend that replays from the start re-sends every command)"
        )
        error = ErrorResponse.model_validate_json(response.read())
    assert error.error == VALIDATION
    assert "Last-Event-ID" in error.detail


def test_stream_every_event_carries_sse_id(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)

    delivered = _stream(client, space, limit=2)
    assert delivered, "expected at least one message on /stream within timeout"
    for sse, _ in delivered:
        _assert_sse_id(sse)


def test_stream_excludes_converse_messages(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)

    with client.converse(space, ConverseRequest(app="conformance", text="hello")) as response:
        response.raise_for_status()
        for _ in parse_sse(response.iter_lines()):
            pass

    delivered = _stream(client, space, limit=5)
    assert delivered, "expected the stream to deliver the memory_updated event"
    assert all(not message.type.startswith("converse.") for _, message in delivered)
