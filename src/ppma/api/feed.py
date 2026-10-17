"""Owner-only PPMA home feed: read confirmed commands, do not invent replies.

The Core decides whether to send ui.notify; this projects only successful
commands targeted to the Megaentrance notification App. Interactive questions
and action inbox semantics remain in scope of #286.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends
from fastapi.responses import StreamingResponse

from ppma.api.local import LOCAL_SPACE
from ppma.core.views import Views

FEED_REFRESH_SECONDS = 2.0


def feed_router(views: Views, dependencies: Sequence[Depends]) -> APIRouter:
    """Use the same loopback and owner guards as the other local GUI routes."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/feed")
    async def items(response: Response) -> list[dict[str, Any]]:
        response.headers["Cache-Control"] = "no-store"
        return await views.feed_items(LOCAL_SPACE)

    @router.get("/_local/feed/events")
    async def events(request: Request) -> StreamingResponse:
        async def frames() -> AsyncIterator[str]:
            previous: str | None = None
            while not await request.is_disconnected():
                current = json.dumps(await views.feed_items(LOCAL_SPACE), sort_keys=True)
                if current != previous:
                    previous = current
                    yield f"data: {current}\n\n"
                else:
                    yield ": waiting\n\n"
                await asyncio.sleep(FEED_REFRESH_SECONDS)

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
