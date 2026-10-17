"""Tests for SSE framing and the heartbeat stream helper (docs/contract.md §8)."""

import asyncio
from collections.abc import AsyncIterator

import anyio
import pytest

from ppma.api.sse import HEARTBEAT, frame, with_heartbeats


def test_frame_with_id_event_and_data() -> None:
    assert frame(data="{}", event="command", id="42") == b"id: 42\nevent: command\ndata: {}\n\n"


def test_frame_splits_multiline_data() -> None:
    assert frame(data="line one\nline two", id="7") == b"id: 7\ndata: line one\ndata: line two\n\n"


def test_frame_without_optional_fields() -> None:
    assert frame(data="payload") == b"data: payload\n\n"


@pytest.mark.anyio
async def test_with_heartbeats_does_not_lose_items() -> None:
    async def source() -> AsyncIterator[bytes]:
        yield b"first\n\n"
        await anyio.sleep(0.05)
        yield b"last\n\n"

    chunks: list[bytes] = []
    with anyio.fail_after(1.0):
        async for chunk in with_heartbeats(source(), interval=0.02):
            chunks.append(chunk)

    assert chunks[0] == b"first\n\n"
    assert chunks[-1] == b"last\n\n"
    assert HEARTBEAT in chunks


@pytest.mark.anyio
async def test_with_heartbeats_stops_when_disconnected() -> None:
    # The source never yields on its own (#236: a timed source raced the hang-up under load), so
    # only heartbeats arrive; after the first, the client hangs up and the next one stops it.
    never = anyio.Event()

    async def source() -> AsyncIterator[bytes]:
        await never.wait()
        yield b"data\n\n"

    hang_up = False

    async def disconnected() -> bool:
        return hang_up

    chunks: list[bytes] = []
    with anyio.fail_after(1.0):
        async for chunk in with_heartbeats(source(), interval=0.02, is_disconnected=disconnected):
            chunks.append(chunk)
            if chunk == HEARTBEAT:
                hang_up = True

    assert chunks == [HEARTBEAT]


@pytest.mark.anyio
async def test_with_heartbeats_ends_with_source() -> None:
    async def source() -> AsyncIterator[bytes]:
        yield b"only\n\n"

    chunks = [chunk async for chunk in with_heartbeats(source(), interval=0.01)]
    assert chunks == [b"only\n\n"]


@pytest.mark.anyio
async def test_with_heartbeats_ends_when_the_server_stops() -> None:
    async def source() -> AsyncIterator[bytes]:
        yield b"first\n\n"
        await asyncio.Event().wait()  # an app's stream: nothing more, ever
        yield b"never\n\n"

    stop = asyncio.Event()
    chunks: list[bytes] = []
    with anyio.fail_after(1.0):
        async for chunk in with_heartbeats(source(), interval=10.0, stop=stop):
            chunks.append(chunk)
            stop.set()

    assert chunks == [b"first\n\n"]
