"""The owner's internal-profiling routes (#1530 §13): the saved switch and what is really on.

Loopback, owner token, same-origin and JSON only, like every ``/_local`` route, and never part of
the north contract. These routes are thin: they call the injected ``ProfilerControl`` and return
its ``ProfileStatus``. They never read the log, never start collection by being polled and never
touch a path a request could choose — the log lives where the host put it.

- ``GET /_local/profiling`` — the saved preference, the effective state, the revision a write must
  match, the dropped count and the log location. Read-only.
- ``PUT /_local/profiling`` ``{enabled, expected_revision}`` — strictly typed, extra fields
  forbidden: 200 with the server's own status, 409 for a stale revision, 422 for a bad body and
  503 when the preference cannot be saved or the writer cannot start. The GUI takes the answer,
  never its own optimistic guess.
"""

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt

from ppma.common.profiling import ProfilerControl, ProfileStatus

__all__ = ["ProfilingSwitch", "profiling_router", "status_body"]


class ProfilingSwitch(BaseModel):
    """One switch write: a strict boolean and the revision the GUI last read."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    expected_revision: StrictInt | None = None


def status_body(status: ProfileStatus) -> dict[str, Any]:
    """The JSON a reader gets: the request, the effect, the revision, loss and the log path."""
    return {
        "enabled_requested": status.enabled_requested,
        "enabled_effective": status.enabled_effective,
        "state": status.state,
        "settings_revision": status.settings_revision,
        "dropped_records": status.dropped_records,
        "last_error_code": status.last_error_code,
        "log_path": status.log_path,
        "active_traces": status.active_traces,
    }


def _same_origin(request: Request) -> None:
    """A browser request must come from this origin; a header cannot reach another site.

    ``Origin`` is the authoritative check; ``Sec-Fetch-Site: cross-site`` covers the request a
    browser sends from another site without an ``Origin`` at all — the same pair ``apps`` checks.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
        if origin.rstrip("/") != expected.rstrip("/"):
            raise HTTPException(
                status_code=403, detail="Cross-origin profiling settings are forbidden"
            )
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-origin profiling settings are forbidden")


def _json_only(request: Request) -> None:
    """A write must declare a JSON body, like every other local settings route."""
    if request.method != "PUT":
        return
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="JSON body required")


def profiling_router(control: ProfilerControl, dependencies: Sequence[Depends]) -> APIRouter:
    """The ``/_local/profiling`` routes behind ``dependencies`` (loopback, auth, owner)."""
    router = APIRouter(
        tags=["local"],
        dependencies=[*dependencies, Depends(_same_origin), Depends(_json_only)],
    )

    @router.get("/_local/profiling")
    def current(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return status_body(control.status())

    @router.put("/_local/profiling")
    async def switch(body: ProfilingSwitch, response: Response) -> dict[str, Any]:
        try:
            status = await control.set_enabled(
                body.enabled, expected_revision=body.expected_revision
            )
        except ValueError as conflict:
            raise HTTPException(
                status_code=409, detail="Profiling settings changed; read them and try again"
            ) from conflict
        except OSError as failure:
            raise HTTPException(
                status_code=503, detail="Profiling settings could not be saved"
            ) from failure
        response.headers["Cache-Control"] = "no-store"
        return status_body(status)

    return router
