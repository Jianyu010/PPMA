"""Owner-only interruption settings and desktop release timer (#1105)."""

from collections.abc import Sequence
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.params import Depends

from ppma.api.inbox import Inbox
from ppma.api.local import LOCAL_SPACE
from ppma.core.core import Core
from ppma.core.interruptions import OwnerSetting
from ppma.core.views import Views


def interruptions_router(
    views: Views, dependencies: Sequence[Depends], inbox: Inbox | None = None
) -> APIRouter:
    """Use the existing loopback, origin and owner guards; GET never reserves a slot."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/interruptions")
    async def current(request: Request) -> dict[str, Any]:
        return await cast(Core, request.app.state.core).interruption_budget(LOCAL_SPACE)

    @router.put("/_local/interruptions")
    async def pin(body: OwnerSetting, request: Request) -> dict[str, Any]:
        return await cast(Core, request.app.state.core).pin_interruptions(LOCAL_SPACE, body)

    @router.post("/_local/interruptions/poll")
    async def poll(request: Request) -> list[dict[str, Any]]:
        released = await cast(Core, request.app.state.core).release_interruptions(LOCAL_SPACE)
        # Held notices may be older than the ordinary 200-item feed window. They must not
        # disappear from the release queue merely because a busy night produced newer ones.
        items = await views.feed_items(LOCAL_SPACE, full=True)
        if inbox is not None:
            items = inbox.overlay(items)
        ready = set(released["ready"])
        # Only display candidates cross this door: historical/held cards stay on the GET feed.
        return [item | {"interruption": "ready"} for item in items if item["id"] in ready]

    return router
