"""Server-Sent Events framing and streaming helpers (docs/contract.md §8).

``frame`` turns one event into ``text/event-stream`` wire bytes; ``with_heartbeats`` wraps an async
source, emitting a ``: ping`` comment between frames so the connection stays alive and a dropped
client can be observed and the stream stopped cleanly.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

HEARTBEAT = b": ping\n\n"
"""A comment-only heartbeat. Clients and SSE parsers ignore it; it only keeps the socket busy."""


def frame(*, data: str, event: str | None = None, id: str | None = None) -> bytes:
    """Encode one SSE event; ``data`` is split into one ``data:`` line per line."""
    lines: list[str] = []
    if id is not None:
        lines.append(f"id: {id}")
    if event is not None:
        lines.append(f"event: {event}")
    for line in data.split("\n"):
        lines.append(f"data: {line}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


async def with_heartbeats(
    source: AsyncIterator[bytes],
    *,
    interval: float,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    stop: asyncio.Event | None = None,
) -> AsyncIterator[bytes]:
    """Yield ``source``'s frames, emitting ``HEARTBEAT`` every ``interval`` seconds of silence.

    The in-flight ``anext(source)`` is raced against a timer rather than wrapped in a timeout, so a
    heartbeat never cancels the source generator (a cancelled async generator is dead). When
    ``is_disconnected`` is provided it is awaited on every heartbeat; a truthy result stops the
    stream so a dropped client connection terminates instead of blocking forever. Setting ``stop``
    (the server is shutting down) ends the stream at once; the client reconnects with its
    ``Last-Event-ID``.
    """
    if stop is not None and stop.is_set():
        return
    item: asyncio.Future[Any] = asyncio.ensure_future(source.__anext__())
    timer: asyncio.Future[Any] = asyncio.ensure_future(asyncio.sleep(interval))
    stopped: asyncio.Future[Any] = asyncio.ensure_future(
        stop.wait() if stop is not None else asyncio.Event().wait()
    )
    try:
        while True:
            done, _ = await asyncio.wait(
                {item, timer, stopped}, return_when=asyncio.FIRST_COMPLETED
            )
            if stopped in done:
                return
            if item in done:
                timer.cancel()
                try:
                    chunk = item.result()
                except StopAsyncIteration:
                    return
                yield chunk
                item = asyncio.ensure_future(source.__anext__())
                timer = asyncio.ensure_future(asyncio.sleep(interval))
            else:
                if is_disconnected is not None and await is_disconnected():
                    item.cancel()
                    return
                yield HEARTBEAT
                timer = asyncio.ensure_future(asyncio.sleep(interval))
    finally:
        item.cancel()
        timer.cancel()
        stopped.cancel()
        await asyncio.gather(item, timer, stopped, return_exceptions=True)
