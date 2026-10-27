"""The Bridge's authenticated loopback management API; PPMA is an ordinary HTTP peer."""

import asyncio
import hmac
from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated

from fastapi import FastAPI, Header, HTTPException, Path, Request, Response
from fastapi.params import Depends
from fastapi.responses import JSONResponse

from ppma_bridge.local import BridgeError, local_url
from ppma_bridge.models import (
    AccountRequest,
    AccountStatus,
    AppCandidate,
    AppLink,
    ConfirmationAnswer,
    ConfirmationResult,
    ConnectorOffer,
    DownloadState,
    FolderRequest,
    Folders,
    LinkRequest,
    PendingConfirmation,
)
from ppma_bridge.service import BridgeService
from ppma_contracts.base import AppId

if TYPE_CHECKING:
    # The installer needs the host extra (filelock, packaging); only a served host passes one.
    from ppma_bridge.accounts import Accounts
    from ppma_bridge.connector_install import Installer


def create_host(
    service: BridgeService,
    key: str,
    *,
    installer: "Installer | None" = None,
    accounts: "Accounts | None" = None,
) -> FastAPI:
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

    # Linked apps' pending confirmations, for PPMA's Feed (#1650): the bridge holds the keys.
    @app.get("/confirmations")
    async def confirmations(response: Response) -> list[PendingConfirmation]:
        response.headers["Cache-Control"] = "no-store"
        return await service.confirmations()

    @app.post("/apps/{app_id}/confirmations/{command_id}")
    async def confirm(
        app_id: AppId,
        command_id: Annotated[str, Path(pattern=r"^[0-9A-Za-z_-]{1,64}$")],
        body: ConfirmationAnswer,
        response: Response,
    ) -> ConfirmationResult:
        response.headers["Cache-Control"] = "no-store"
        return await service.confirm(app_id, command_id, body)

    # A linked app's watched folders (#663): the bridge holds its pairing key, PPMA does not.
    @app.get("/apps/{app_id}/folders")
    async def folders(app_id: AppId, response: Response) -> Folders:
        response.headers["Cache-Control"] = "no-store"
        return await service.folders(app_id)

    @app.post("/apps/{app_id}/folders")
    async def add_folder(app_id: AppId, body: FolderRequest, response: Response) -> Folders:
        response.headers["Cache-Control"] = "no-store"
        return await service.add_folder(app_id, body)

    @app.post("/apps/{app_id}/folders/remove")
    async def remove_folder(app_id: AppId, body: FolderRequest, response: Response) -> Folders:
        response.headers["Cache-Control"] = "no-store"
        return await service.remove_folder(app_id, body)

    if installer is not None:
        # The owner adds connectors this install offers (#543); a name, never a path or a URL.
        connectors = installer
        lock = asyncio.Lock()

        @app.get("/connectors")
        async def offered(response: Response) -> list[ConnectorOffer]:
            response.headers["Cache-Control"] = "no-store"
            return await asyncio.to_thread(connectors.listing)

        @app.get("/connectors/downloads")
        async def downloads(response: Response) -> DownloadState:
            response.headers["Cache-Control"] = "no-store"
            if connectors.downloads is None:
                return DownloadState(state="rolling")
            status = await asyncio.to_thread(connectors.downloads.status)
            return DownloadState(state=status.state, release=status.release)

        @app.post("/connectors/{app_id}", status_code=201)
        async def add(app_id: AppId, response: Response) -> ConnectorOffer:
            response.headers["Cache-Control"] = "no-store"
            async with lock:
                return await asyncio.to_thread(connectors.install, app_id)

        @app.delete("/connectors/{app_id}", status_code=204)
        async def remove(app_id: AppId) -> Response:
            async with lock:
                if app_id in service.store.links:
                    # Its credentials and sync state stay in the vault until the owner forgets
                    # them; only the code goes, and only once nothing is linked to it.
                    raise BridgeError("Unlink this connector before removing it.", 409)
                if accounts is not None and accounts.signing_in(app_id):
                    # Its sign-in would finish against code that is gone; the GUI cannot always
                    # tell (its status reads may fail), so the bridge decides.
                    raise BridgeError("A sign-in to this connector is still running.", 423)
                await asyncio.to_thread(connectors.remove, app_id)
            return Response(status_code=204, headers={"Cache-Control": "no-store"})

    if accounts is not None:
        # Connecting an added connector's account from the GUI (#543), as ``ppma-bridge connect``.
        signin = accounts

        @app.get("/connectors/{app_id}/account")
        async def account(app_id: AppId, response: Response) -> AccountStatus:
            response.headers["Cache-Control"] = "no-store"
            return await asyncio.to_thread(signin.status, app_id)

        @app.post("/connectors/{app_id}/account", status_code=202)
        async def connect(app_id: AppId, body: AccountRequest, response: Response) -> AccountStatus:
            response.headers["Cache-Control"] = "no-store"
            return await signin.connect(app_id, body)

        @app.delete("/connectors/{app_id}/account")
        async def cancel(app_id: AppId, response: Response) -> AccountStatus:
            # Stops a running sign-in (#658); the account connected before, if any, stays.
            response.headers["Cache-Control"] = "no-store"
            return await signin.cancel(app_id)

    return app
