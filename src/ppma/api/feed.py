"""Owner-only PPMA home feed: read confirmed commands, do not invent replies.

The Core decides whether to send ui.notify; this projects only successful
commands targeted to the Megaentrance notification App. Interactive questions
and action inbox semantics remain in scope of #286.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends
from fastapi.responses import StreamingResponse

from ppma.api.local import LOCAL_SPACE
from ppma.core.views import Views

FEED_REFRESH_SECONDS = 2.0


class _Snapshot:
    """The feed's items, read and serialised once per refresh window for every client.

    Each open GUI polls on a clock of its own, so without this every one of them lists the
    command and label sets and rebuilds and sorts the whole item list again, and the cost of the
    feed grows with the number of open tabs rather than with the data. A window of one refresh
    interval takes nothing away from any client: none of them ever saw anything younger.
    """

    def __init__(self) -> None:
        self._reading = asyncio.Lock()
        self._serialised = ""
        self._read_at = float("-inf")

    async def current(self, views: Views) -> str:
        """This window's items as JSON — the read this tick, or the one already inside it."""
        async with self._reading:
            now = time.monotonic()
            if now - self._read_at >= FEED_REFRESH_SECONDS:
                self._serialised = json.dumps(await views.feed_items(LOCAL_SPACE), sort_keys=True)
                self._read_at = now
            return self._serialised


def _stopping(request: Request) -> asyncio.Event:
    """The event ``stop_streams`` sets — the same seam ``/stream`` is ended through (#495)."""
    return cast(asyncio.Event, request.app.state.stopping)


async def _waited_out_the_interval(stopping: asyncio.Event) -> bool:
    """Wait one refresh interval; report whether the server began stopping while waiting.

    Sleeping the interval out would leave this stream connected during shutdown until uvicorn's
    graceful-shutdown timeout cancelled it, which is the wait #495 removed for ``/stream``.
    """
    try:
        await asyncio.wait_for(stopping.wait(), timeout=FEED_REFRESH_SECONDS)
    except TimeoutError:
        return False
    return True


def feed_router(views: Views, dependencies: Sequence[Depends]) -> APIRouter:
    """Use the same loopback and owner guards as the other local GUI routes."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))
    snapshot = _Snapshot()

    @router.get("/_local/feed")
    async def items(response: Response) -> list[dict[str, Any]]:
        response.headers["Cache-Control"] = "no-store"
        return await views.feed_items(LOCAL_SPACE)

    @router.get("/_local/feed/events")
    async def events(request: Request) -> StreamingResponse:
        stopping = _stopping(request)

        async def frames() -> AsyncIterator[str]:
            previous: str | None = None
            while not stopping.is_set() and not await request.is_disconnected():
                current = await snapshot.current(views)
                if current != previous:
                    previous = current
                    yield f"data: {current}\n\n"
                else:
                    yield ": waiting\n\n"
                if await _waited_out_the_interval(stopping):
                    return

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/_local/feed/{item_id}/why")
    async def why(item_id: str, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        matched = next(
            (item for item in await views.feed_items(LOCAL_SPACE) if item["id"] == item_id),
            None,
        )
        if matched is None or not isinstance(matched["decision_id"], str):
            raise HTTPException(status_code=404, detail="No delivered item to explain.")
        explanation = await views.explanation(LOCAL_SPACE, matched["decision_id"])
        if explanation is None:
            raise HTTPException(status_code=404, detail="The decision is not available.")
        return explanation.model_dump(mode="json")

    return router
