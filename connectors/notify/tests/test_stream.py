"""The unreadable-frame skip (rule 1, #548): a bad frame between two good ones is dropped."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from ppma_notify.client import SkippingContractClient

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

pytestmark = pytest.mark.anyio

START = datetime(2026, 10, 18, 12, 0, 0, tzinfo=UTC)


def _command() -> Message:
    now = START
    return Message(
        id=new_ulid(now),
        kind=Kind.COMMAND,
        type="ui.notify",
        space="me",
        source=Source(app="ppma", app_version="0.1.0"),
        target="notify",
        occurred_at=now,
        expires_at=now + timedelta(seconds=300),
        confidence=1.0,
        rationale="test",
        decision_id=new_ulid(now),
        payload={"title": "Hi", "body": "There"},
    )


def _client(body: str) -> SkippingContractClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )

    return SkippingContractClient(
        "https://ppma.test", "dev", space="me", app="notify", transport=httpx.MockTransport(handler)
    )


async def test_unreadable_frame_between_two_good_ones_is_skipped() -> None:
    first, second = _command(), _command()
    body = (
        f"id: 1\nevent: command\ndata: {first.model_dump_json()}\n\n"
        "id: 2\nevent: command\ndata: {not-json}\n\n"
        f"id: 3\nevent: command\ndata: {second.model_dump_json()}\n\n"
    )
    client = _client(body)
    try:
        frames = [frame async for frame in client.stream_frames()]
    finally:
        await client.aclose()

    assert [frame.id for frame in frames] == ["1", "3"]
    assert [frame.message.id for frame in frames] == [first.id, second.id]
