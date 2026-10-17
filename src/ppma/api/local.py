"""PPMA's local observation routes: ledger, status and settle (outside the north contract; #113).

Served on every profile under ``/_local/`` (the prefix of the GUI's local API,
docs/specs/ppma-app.md §3), for loopback clients only, and for the owner only: the same bearer
token the contract's owner routes take (any token under ``--auth dev``). They read; nothing here
changes state.

- ``GET /_local/ledger`` — the ledger tap: what this server committed since it started, as
  rendered entries with per-space ascending cursors (``after``/``limit`` page it).
- ``GET /_local/status`` — idle / working / waiting, the running and recent activities, owed
  commands and dispatches, failed dispatches and, when the agent keeps one, its call tally;
  ``flow`` counts the flow policy's rule-13 holds and the engine's refusals (ADR-0033, #437).
- ``POST /_local/settle`` — wait until the work accepted so far has settled (lanes empty, no
  running task, no command a listening app still owes an answer to); ``504`` if it has not within
  ``timeout`` seconds. No clock moves: a timer due later is not waited for.
- ``GET /_local/flow/event-types`` — every event type the registered manifests declare, with its
  declared sensitivity label: what the app's Privacy area offers to relabel (ADR-0033, #433).

These replace the demo profile's ``/_demo/ledger``, ``/_demo/status`` and ``/_demo/drain``
(ADR-0031).
"""

import ipaddress
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.params import Depends
from pydantic import BaseModel, ConfigDict, Field

from ppma.core.views import Views
from ppma.runtime.observe.activity import ActivityBoard
from ppma.runtime.observe.flow import FlowHolds
from ppma.runtime.observe.tap import LedgerTap
from ppma.runtime.service import Runtime

LOCAL_SPACE = "me"
"""The space the PPMA app (the GUI) and its importer use: v0 keeps one living memory per user."""

DEFAULT_SETTLE_TIMEOUT = 600.0
"""Wall seconds ``POST /_local/settle`` waits unless the body says otherwise."""


def is_loopback(host: str | None) -> bool:
    """Whether ``host`` (an address, or ``localhost``) is this machine's loopback."""
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def loopback_only(request: Request) -> None:
    """403 unless the request comes from this machine."""
    host = request.client.host if request.client is not None else None
    if not is_loopback(host):
        raise HTTPException(status_code=403, detail="local routes serve loopback clients only")


@dataclass(frozen=True, slots=True)
class LocalState:
    """What the local routes read: the tap, the activity board, the agent's tally (optional),
    the rule-13 hold counts (optional)."""

    tap: LedgerTap
    activity: ActivityBoard
    inference: Callable[[], Any] | None = None
    flow: FlowHolds | None = None


def _flow(local: LocalState, space: str, inference: Any) -> dict[str, Any]:
    """How often the flow policy blocked (ADR-0033, #437): rule-13 holds in ``space`` and the
    engine's refusals by task (``None`` when there is no tally; refusals are not per space)."""
    refused: dict[str, Any] | None = None
    if isinstance(inference, dict):
        tasks = inference.get("tasks") or {}
        by_task = {
            task: counts["not_cleared"]
            for task, counts in sorted(tasks.items())
            if isinstance(counts, dict) and counts.get("not_cleared")
        }
        total = (inference.get("failures") or {}).get("not_cleared", 0)
        refused = {"total": total, "tasks": by_task}
    return {
        "holds": (local.flow or FlowHolds()).snapshot(space),
        "refused": refused,
    }


def _local(request: Request) -> LocalState:
    return cast(LocalState, request.app.state.local)


def _runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SettleRequest(BaseModel):
    """Optional wall-seconds bound for a settle."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    timeout: float | None = Field(default=None, gt=0)


def local_router(dependencies: Sequence[Depends]) -> APIRouter:
    """The ``/_local`` observation routes behind ``dependencies`` (loopback, then owner auth)."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/ledger")
    async def ledger(
        request: Request,
        space: str = LOCAL_SPACE,
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=10000)] = 200,
    ) -> dict[str, Any]:
        """Tap entries of ``space`` with ``cursor > after`` (diagnostic only)."""
        tap = _local(request).tap
        head, entries = tap.snapshot(space, after=after, limit=limit)
        return {
            "space": space,
            "head": head,
            "first": tap.first(space),
            "now": _now(),
            "entries": entries,
        }

    @router.get("/_local/status")
    async def status(request: Request, space: str = LOCAL_SPACE) -> dict[str, Any]:
        """What PPMA is doing in ``space`` right now (idle/working/waiting; diagnostic only)."""
        local = _local(request)
        inference = local.inference() if local.inference is not None else None
        return {
            "space": space,
            "now": _now(),
            **await local.activity.snapshot(space),
            "inference": inference,
            "flow": _flow(local, space, inference),
        }

    @router.post("/_local/settle")
    async def settle(
        request: Request, space: str = LOCAL_SPACE, body: SettleRequest | None = None
    ) -> dict[str, Any]:
        """Wait until accepted work has settled; ``504`` if it has not in time.

        The caller (a soak driver, a test) has first made its apps deliver what they hold, so
        everything sent is accepted. ``head`` is the tap's head in ``space``; ``issued`` counts the
        commands issued to each app there, so an app can tell none is still on the wire to it.
        """
        bound = body.timeout if body is not None and body.timeout else DEFAULT_SETTLE_TIMEOUT
        if not await _runtime(request).settle(bound):
            raise HTTPException(status_code=504, detail=f"PPMA did not settle within {bound:g} s")
        tap = _local(request).tap
        head, _ = tap.snapshot(space, after=10**12, limit=1)
        return {"space": space, "head": head, "issued": tap.issued(space), "now": _now()}

    @router.get("/_local/flow/event-types")
    async def event_types(request: Request) -> list[dict[str, Any]]:
        """The event types of the registered manifests and their declared labels."""
        return await cast(Views, request.app.state.views).event_types()

    return router
