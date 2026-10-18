"""The owner's timezone routes (#668): what zone PPMA writes the user's times in.

Loopback and owner only, like every ``/_local`` route, in the PPMA app's space (``me``).

- ``GET /_local/timezone`` — the resolved zone and how it was set: ``{zone, source, detected,
  detected_at, pinned, pinned_at}``; ``source`` is ``pinned``, ``detected`` or ``default`` (the
  host's zone).
- ``POST /_local/timezone/detected`` ``{zone}`` — the zone the app's page found
  (``Intl.DateTimeFormat().resolvedOptions().timeZone``), sent on every load, so PPMA follows
  the user when they travel. A zone already held commits nothing; a pinned zone still wins.
- ``PUT /_local/timezone`` ``{zone}`` — pin a zone; only ``{zone: null}`` goes back to automatic.

An unknown IANA name is a 422; nothing is committed.
"""

from collections.abc import Sequence
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.params import Depends
from pydantic import BaseModel, ConfigDict, Field

from ppma.api.local import LOCAL_SPACE
from ppma.core.core import Core


class DetectedZone(BaseModel):
    """The zone the PPMA app's page detected."""

    model_config = ConfigDict(extra="forbid")

    zone: str = Field(min_length=1, max_length=64)


class PinnedZone(BaseModel):
    """The zone the owner pins, or ``None`` for automatic (required: a body without it is a 422,
    never an unpin)."""

    model_config = ConfigDict(extra="forbid")

    zone: str | None = Field(..., min_length=1, max_length=64)


def _core(request: Request) -> Core:
    return cast(Core, request.app.state.core)


def timezone_router(dependencies: Sequence[Depends]) -> APIRouter:
    """The ``/_local/timezone`` routes behind ``dependencies`` (loopback, then owner auth)."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/timezone")
    async def current(request: Request) -> dict[str, Any]:
        return (await _core(request).timezone(LOCAL_SPACE)).as_json()

    @router.post("/_local/timezone/detected")
    async def detected(body: DetectedZone, request: Request) -> dict[str, Any]:
        try:
            setting = await _core(request).detect_timezone(LOCAL_SPACE, body.zone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown timezone {body.zone!r}.") from exc
        return setting.as_json()

    @router.put("/_local/timezone")
    async def pin(body: PinnedZone, request: Request) -> dict[str, Any]:
        try:
            setting = await _core(request).pin_timezone(LOCAL_SPACE, body.zone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown timezone {body.zone!r}.") from exc
        return setting.as_json()

    return router
