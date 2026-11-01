"""Owner-only interruption settings and desktop release timer (#1105)."""

from collections.abc import Sequence
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.params import Depends

from ppma.api.inbox import Inbox
from ppma.api.local import LOCAL_SPACE
from ppma.core.core import Core
from ppma.core.interruptions import OwnerSetting


def interruptions_router(dependencies: Sequence[Depends], inbox: Inbox | None = None) -> APIRouter:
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
        # Deliveries are not commands, so the release timer sees one only when the surface that
        # holds them reports it as asking the owner for something (#2232). The budget stays in
        # the Core: quiet hours, the daily cap and one reservation per id all still apply.
        needs = inbox.deliveries.waiting if inbox is not None else None
        released = await cast(Core, request.app.state.core).release_interruptions(
            LOCAL_SPACE, needs=needs
        )
        # The release already built these items, including ready ones whose command is older
        # than the ordinary 200-item feed window. Ready items may be announced now; held ones
        # are the still-open questions the desktop must keep in view without announcing again.
        items = [item | {"interruption": "ready"} for item in released["items"]] + [
            item | {"interruption": "held"} for item in released["waiting"]
        ]
        if inbox is not None:
            # PPMA's reply to the owner's own request is no interruption PPMA chose (#919): it is
            # never budgeted, and the desktop announces it while its window is not focused.
            replies = [
                item | {"interruption": "ready"}
                for item in await inbox.requests()
                if item["kind"] == "answer"
            ]
            items = inbox.overlay(items) + replies
        return items

    return router
