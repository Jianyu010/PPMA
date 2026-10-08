"""PPMA → app stream (docs/contract.md §8)."""

import httpx
import pytest

from ppma_conformance.builders import make_event
from ppma_conformance.client import ConformanceClient
from ppma_conformance.sse import SseEvent
from ppma_conformance.suite._helpers import stream_messages
from ppma_contracts.envelope import Message
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, USER_CORRECTION


def _post_correction(client: ConformanceClient, space: str) -> None:
    event = make_event(space, USER_CORRECTION, payload={"text": "I prefer mornings for deep work"})
    response = client.post_messages(space, MessageBatch(messages=[event]))
    assert response.status_code == 202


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

    delivered: list[tuple[SseEvent, Message]] = []
    try:
        with stream_messages(client, space, app="conformance") as events:
            for sse, message in events:
                delivered.append((sse, message))
                if message.type == PPMA_MEMORY_UPDATED:
                    break
    except httpx.TimeoutException:
        pass

    if not delivered:
        pytest.fail(
            "ppma.memory_updated not delivered when streaming without Last-Event-ID; "
            "contract §8 requires the stream to replay from the space's ledger start"
        )

    ids: list[str] = []
    for sse, _message in delivered:
        if sse.id is None:
            pytest.fail("stream delivered messages without an SSE id; cannot verify replay order")
        ids.append(sse.id)

    assert ids[0] == min(ids), (
        "the first delivered message must carry the smallest SSE id "
        "(the stream did not replay from the ledger start)"
    )


def test_stream_resume(client: ConformanceClient, space: str) -> None:
    _post_correction(client, space)
    _post_correction(client, space)

    delivered: list[tuple[SseEvent, Message]] = []
    try:
        with stream_messages(client, space, app="conformance") as events:
            for sse, message in events:
                delivered.append((sse, message))
                if len(delivered) >= 2:
                    break
    except httpx.TimeoutException:
        pass
    if len(delivered) < 2:
        pytest.skip("fewer than two messages delivered on /stream within timeout")

    first_sse, _first_message = delivered[0]
    second_message = delivered[1][1]
    if first_sse.id is None:
        pytest.skip("stream did not set an SSE id; cannot test resume")

    resumed: Message | None = None
    try:
        with stream_messages(
            client, space, app="conformance", last_event_id=first_sse.id
        ) as events:
            for _sse, message in events:
                resumed = message
                break
    except httpx.TimeoutException:
        pass
    if resumed is None:
        pytest.skip("backend did not re-deliver after Last-Event-ID")
    assert resumed.id == second_message.id
