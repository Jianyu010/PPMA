"""Loopback-only local HyperAgent setup API (Issue #289).

These endpoints are NOT added to the versioned North Contract. They are for the
local PPMA desktop setup UI, not app integrations or externally bound servers.
"""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ppma.hyper_agent.ports.settings import (
    EngineSettings,
    EngineUpdate,
    EngineView,
    Slot,
    TrustUpdate,
)

_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _local_only(request: Request, setup_token: str) -> None:
    """Require a loopback peer, loopback Host and same-origin browser request.

    A desktop deployment must additionally bind the listener to loopback.
    This mitigates browser CSRF and DNS rebinding; it is not an OS-user auth
    boundary against an untrusted process already running under that user.
    """
    supplied = request.headers.get("X-PPMA-Setup-Token", "")
    # str compare_digest rejects non-ASCII characters with TypeError.
    # Reject malformed byte headers as unauthorized, never HTTP 500.
    valid = supplied.isascii() and hmac.compare_digest(
        supplied.encode("ascii"), setup_token.encode("ascii")
    )
    if not supplied or not valid:
        raise HTTPException(status_code=401, detail="Valid local setup token required")
    client = request.client.host if request.client else None
    host = request.headers.get("host", "")
    parsed = urlsplit("http://" + host)
    if (
        client not in {"127.0.0.1", "::1"}
        or parsed.hostname not in _LOOPBACK
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise HTTPException(status_code=403, detail="Settings API is local-only")
    origin = request.headers.get("origin")
    if origin is not None:
        expected = f"{request.url.scheme}://{host}"
        if origin.rstrip("/") != expected:
            raise HTTPException(status_code=403, detail="Cross-origin settings are forbidden")
    if request.method in {"PUT", "PATCH"}:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
        if content_type != "application/json":
            raise HTTPException(status_code=415, detail="JSON body required")


def router_for(manager: EngineSettings, *, setup_token: str) -> APIRouter:
    """Bind a Settings port without importing bootstrap or any vendor adapter."""

    def authorize(request: Request) -> None:
        _local_only(request, setup_token)

    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/_local/engines", response_model=list[EngineView])
    def list_engines(response: Response) -> list[EngineView]:
        response.headers["Cache-Control"] = "no-store"
        return manager.views()

    @router.get("/_local/engines/health", response_model=list[EngineView])
    async def engine_health(response: Response) -> list[EngineView]:
        """Opt-in bounded readiness probes; plain settings reads stay offline."""
        response.headers["Cache-Control"] = "no-store"
        return await manager.refresh_health()

    @router.put("/_local/engines/{slot}", response_model=EngineView)
    def update_engine(slot: Slot, payload: EngineUpdate, response: Response) -> EngineView:
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.update(slot, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except (OSError, RuntimeError):
            raise HTTPException(
                status_code=503, detail="Unable to save engine settings or OS keychain credential"
            ) from None

    @router.put("/_local/engines/{slot}/trust", response_model=EngineView)
    def update_trust(slot: Slot, payload: TrustUpdate, response: Response) -> EngineView:
        """Pin what this slot's engine may see (ADR-0033 decision 6); never from its address."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.set_trust(slot, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.post("/_local/engines/{slot}/test", response_model=EngineView)
    async def test_engine(slot: Slot, response: Response) -> EngineView:
        response.headers["Cache-Control"] = "no-store"
        return await manager.test(slot)

    return router
