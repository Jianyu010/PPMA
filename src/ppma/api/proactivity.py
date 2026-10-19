"""The owner's proactivity routes (#820): how readily PPMA acts on its own.

Loopback and owner only, like every ``/_local`` route, in the PPMA app's space (``me``).

- ``GET /_local/proactivity`` — ``{value, level, pinned, set_at, levels, window_days, counts}``:
  the stop in force, every stop with its one-line summary, and what PPMA did in the last
  ``window_days`` (``asks``, ``notifications``, ``actions``, ``missions``, and the wakes the dial
  ``held``).
- ``PUT /_local/proactivity`` ``{value}`` — a number in ``[0, 1]``; the Core snaps it to the
  nearest stop. Outside that range is a 422; nothing is committed.
"""

from collections.abc import Sequence
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.params import Depends
from pydantic import BaseModel, ConfigDict, Field

from ppma.api.local import LOCAL_SPACE
from ppma.core.core import Core


class ProactivityValue(BaseModel):
    """The dial's new value (required)."""

    model_config = ConfigDict(extra="forbid")

    value: float = Field(..., ge=0.0, le=1.0)


def _core(request: Request) -> Core:
    return cast(Core, request.app.state.core)


def proactivity_router(dependencies: Sequence[Depends]) -> APIRouter:
    """The ``/_local/proactivity`` routes behind ``dependencies`` (loopback, then owner auth)."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/proactivity")
    async def current(request: Request) -> dict[str, Any]:
        return await _core(request).proactivity(LOCAL_SPACE)

    @router.put("/_local/proactivity")
    async def pin(body: ProactivityValue, request: Request) -> dict[str, Any]:
        return await _core(request).set_proactivity(LOCAL_SPACE, body.value)

    return router
