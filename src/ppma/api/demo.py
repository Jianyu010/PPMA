"""Demo-only operational routes: clock, reset and ledger (outside the north contract; PPMA#54).

Mounted only for the ``demo`` profile. These routes are the suite director's control surface and
the PPMA stage's diagnostic feed; they carry **no auth** (the demo runs behind a loopback proxy)
and add nothing to the v0 contract, so no contract release is needed. The contract routes keep
their auth.
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.types import ASGIApp, Receive, Scope, Send

from ppma.runtime.demo.clock import ClockRewindError, SettleTimeoutError
from ppma.runtime.demo.controller import DemoController

DEFAULT_DEMO_SPACE = "demo"
"""The space the director and stage use unless they pass another."""

router = APIRouter(tags=["demo"])


class ClockPatch(BaseModel):
    """A clock move: exactly one of ``now`` (jump) or ``advance_seconds`` (forward step)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    now: str | None = None
    advance_seconds: float | None = None

    @model_validator(mode="after")
    def _validate(self) -> "ClockPatch":
        if (self.now is None) == (self.advance_seconds is None):
            raise ValueError("provide exactly one of 'now' or 'advance_seconds'")
        if self.advance_seconds is not None and self.advance_seconds < 0:
            raise ValueError("advance_seconds must not be negative")
        return self


def _controller(request: Request) -> DemoController:
    controller: DemoController | None = getattr(request.app.state, "demo", None)
    if controller is None:
        raise HTTPException(status_code=404, detail="the demo profile is not active")
    return controller


@router.get("/_demo/clock")
async def get_clock(request: Request) -> dict[str, Any]:
    """Report the current sim time and take epoch."""
    generation = _controller(request).current
    return {
        "now": generation.clock.now().isoformat(),
        "epoch": generation.epoch,
        "unsettled": generation.clock.unsettled,
    }


@router.post("/_demo/clock")
async def set_clock(body: ClockPatch, request: Request) -> dict[str, Any]:
    """Move the sim clock by an absolute ``now`` or a non-negative ``advance_seconds``."""
    generation = _controller(request).current
    try:
        if body.now is not None:
            await generation.clock.set(datetime.fromisoformat(body.now))
        else:
            assert body.advance_seconds is not None
            await generation.clock.advance_seconds(body.advance_seconds)
    except ClockRewindError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "now": generation.clock.now().isoformat(),
        "epoch": generation.epoch,
        "unsettled": generation.clock.unsettled,
    }


class DrainRequest(BaseModel):
    """Optional wall-seconds bound for a drain (default: the take's settle bound)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    timeout: float | None = Field(default=None, gt=0)


@router.post("/_demo/drain")
async def drain(request: Request, body: DrainRequest | None = None) -> dict[str, Any]:
    """Acknowledge-then-settle barrier: record every admitted message and finish its work.

    The caller (the director) has first made every app deliver what it holds, so everything
    sent is admitted; this waits for PPMA to record and process it without a quiet window.
    Answers ``504`` if the take does not go idle in time. ``head`` is the ledger head; ``issued``
    counts the commands issued to each app, so an app can tell none is still on the wire to it.
    """
    generation = _controller(request).current
    try:
        await generation.clock.drain(body.timeout if body else None)
    except SettleTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    if generation.runtime.stranded:
        raise HTTPException(
            status_code=500,
            detail=(
                f"{generation.runtime.stranded} accepted message(s) could not be recorded and "
                "stay staged; the ledger is incomplete"
            ),
        )
    head, _ = generation.tap.snapshot(DEFAULT_DEMO_SPACE, after=10**12, limit=1)
    return {
        "head": head,
        "issued": generation.tap.issued(DEFAULT_DEMO_SPACE),
        "now": generation.clock.now().isoformat(),
        "epoch": generation.epoch,
        "unsettled": generation.clock.unsettled,
    }


@router.post("/_demo/reset")
async def reset(request: Request) -> dict[str, Any]:
    """Start a fresh take: new clock, runtime, stores, core, views, epoch."""
    generation = await _controller(request).reset()
    return {"epoch": generation.epoch, "now": generation.clock.now().isoformat()}


@router.get("/_demo/ledger")
async def ledger(
    request: Request,
    space: str = DEFAULT_DEMO_SPACE,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=10000)] = 200,
) -> dict[str, Any]:
    """Snapshot the demo tap: entries with ``cursor > after`` for ``space`` (diagnostic only)."""
    generation = _controller(request).current
    head, entries = generation.tap.snapshot(space, after=after, limit=limit)
    return {
        "space": space,
        "head": head,
        "clock": generation.clock.now().isoformat(),
        "epoch": generation.epoch,
        "entries": entries,
    }


@router.get("/_demo/status")
async def status(request: Request, space: str = DEFAULT_DEMO_SPACE) -> dict[str, Any]:
    """Report what PPMA is doing in ``space`` right now (idle/working/waiting; diagnostic only)."""
    generation = _controller(request).current
    return {
        "space": space,
        "epoch": generation.epoch,
        "clock": generation.clock.now().isoformat(),
        **await generation.activity.snapshot(space),
    }


class BeatMark(BaseModel):
    """Bracket a director beat around app input, drain and the resulting effects."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=160)
    phase: str = Field(pattern="^(start|end)$")
    budget_seconds: float | None = Field(default=None, gt=0)


@router.post("/_demo/beat")
async def mark_beat(
    body: BeatMark, request: Request, space: str = DEFAULT_DEMO_SPACE
) -> dict[str, Any]:
    generation = _controller(request).current
    if generation.runtime.busy(generation.clock.parked):
        raise HTTPException(status_code=409, detail="drain pending work before marking a beat")
    metrics = generation.activity.metrics
    try:
        if body.phase == "start":
            metrics.start_beat(space, body.name, body.budget_seconds)
        else:
            metrics.end_beat(space, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return metrics.snapshot(space)


class DemoIsolation:
    """Bind each request to one generation with a shared lease; reset takes it exclusively."""

    def __init__(self, app: ASGIApp, controller: DemoController) -> None:
        self.app = app
        self.controller = controller

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/_demo/reset":
            await self.app(scope, receive, send)
            return
        streaming = scope["path"].endswith("/stream")
        async with self.controller.lease() as generation:
            scope.setdefault("state", {})["demo_generation"] = generation
            if not streaming:
                await self.app(scope, receive, send)
                return
        await self.app(scope, receive, send)
