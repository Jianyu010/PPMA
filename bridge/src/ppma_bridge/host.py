"""The Bridge's authenticated loopback management API; PPMA is an ordinary HTTP peer."""

import hmac
from collections.abc import Sequence
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.params import Depends
from fastapi.responses import JSONResponse

from ppma_bridge.local import BridgeError, local_url
from ppma_bridge.models import AppCandidate, AppLink, LinkRequest
from ppma_bridge.service import BridgeService
from ppma_contracts.base import AppId


def create_host(service: BridgeService, key: str) -> FastAPI:
    """No CORS and no public bind; the browser reaches this only through PPMA's owner proxy."""
    if len(key) < 32:
        raise ValueError("Bridge management credential must have at least 32 characters")

    def authenticate(request: Request) -> None:
        if request.client is None or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
            raise HTTPException(403, "Bridge serves loopback clients only.")
        try:
            local_url(str(request.base_url))
        except BridgeError as exc:
            raise HTTPException(403, "Bridge requires a loopback Host.") from exc
        if request.headers.get("origin") is not None:
            raise HTTPException(403, "Use PPMA's same-origin owner proxy.")
        header = request.headers.get("authorization", "")
        actual = header.removeprefix("Bearer ")
        if not header.startswith("Bearer ") or not hmac.compare_digest(
            actual.encode(), key.encode()
        ):
            raise HTTPException(401, "Bridge management credential required.")

    dependencies: Sequence[Depends] = [Depends(authenticate)]
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, dependencies=list(dependencies))

    @app.exception_handler(BridgeError)
    async def bridge_error(request: Request, exc: BridgeError) -> JSONResponse:
        return JSONResponse(
            {"detail": str(exc)}, status_code=exc.status, headers={"Cache-Control": "no-store"}
        )

    @app.get("/health")
    async def health() -> dict[str, int]:
        return {"protocol": 1}

    @app.get("/apps")
    async def links(response: Response) -> list[AppLink]:
        response.headers["Cache-Control"] = "no-store"
        return await service.list_links()

    @app.get("/apps/available")
    async def available(response: Response) -> list[AppCandidate]:
        response.headers["Cache-Control"] = "no-store"
        return await service.available()

    @app.post("/apps", status_code=201)
    async def link(
        body: LinkRequest,
        ppma_url: Annotated[str, Header(alias="X-PPMA-URL")],
        owner: Annotated[str, Header(alias="X-PPMA-Owner-Token")],
    ) -> AppLink:
        return await service.link(body, local_url(ppma_url), owner)

    @app.delete("/apps/{app_id}", status_code=204)
    async def unlink(
        app_id: AppId,
        ppma_url: Annotated[str, Header(alias="X-PPMA-URL")],
        owner: Annotated[str, Header(alias="X-PPMA-Owner-Token")],
    ) -> Response:
        await service.unlink(app_id, local_url(ppma_url), owner)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return app
