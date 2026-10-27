"""Thin owner-only GUI routes; the bridge manages native connections over HTTP."""

import logging
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends

from ppma.api.app_links import (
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
from ppma.api.bridge_proxy import BridgeError, local_url
from ppma.api.local import LOCAL_SPACE
from ppma.runtime.observe.liveness import Liveness
from ppma_contracts.base import AppId

logger = logging.getLogger(__name__)


class Apps(Protocol):
    """Local connection manager, injected by bootstrap."""

    async def available(self) -> list[AppCandidate]: ...
    async def list_links(self) -> list[AppLink]: ...
    async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink: ...
    async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None: ...


@runtime_checkable
class Connectors(Protocol):
    """The connectors this install ships: added, removed and their accounts connected (#543)."""

    async def connectors(self) -> list[ConnectorOffer]: ...
    async def connector_downloads(self) -> DownloadState: ...
    async def add_connector(self, app_id: str) -> ConnectorOffer: ...
    async def remove_connector(self, app_id: str) -> None: ...
    async def account(self, app_id: str) -> AccountStatus: ...
    async def connect_account(self, app_id: str, request: AccountRequest) -> AccountStatus: ...
    async def cancel_account(self, app_id: str) -> AccountStatus: ...


@runtime_checkable
class AppConfirmations(Protocol):
    """Linked apps' own pending confirmations, listed and answered in the Feed (#1650)."""

    async def confirmations(self) -> list[PendingConfirmation]: ...
    async def confirm(
        self, app_id: str, command_id: str, answer: ConfirmationAnswer
    ) -> ConfirmationResult: ...


@runtime_checkable
class AppFolders(Protocol):
    """The folders a linked app watches, changed from the GUI (#663)."""

    async def folders(self, app_id: str) -> Folders: ...
    async def add_folder(self, app_id: str, folder: FolderRequest) -> Folders: ...
    async def remove_folder(self, app_id: str, folder: FolderRequest) -> Folders: ...


def apps_router(
    service: Apps, dependencies: Sequence[Depends], *, liveness: Liveness | None = None
) -> APIRouter:
    """Serve the GUI's existing four routes without changing the north contract."""

    def local_request(request: Request, response: Response) -> None:
        # Validate Host before forwarding owner credentials to PPMA's own HTTP API.
        try:
            local_url(str(request.base_url))
        except BridgeError as exc:
            raise HTTPException(403, "App settings require a local PPMA address.") from exc
        origin = request.headers.get("origin")
        if origin is not None and origin.rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "App settings require a same-origin request.")
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "App settings require a same-origin request.")
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(dependencies=[*dependencies, Depends(local_request)])

    async def overlaid(card: AppLink) -> AppLink:
        """The bridge reports a link's metadata only, so the ledger's projection is its status.

        Every card the owner sees goes through here, whether it was just linked or listed, so the
        POST response cannot disagree with the GET the Apps page reads next. The overlay is
        best-effort: a ledger read that fails costs the card its freshness only, because a route
        that failed instead would report a link that did happen as an error to retry.
        """
        if liveness is None or card.status == "not_supported":
            return card
        try:
            update = await liveness.snapshot(LOCAL_SPACE, card.app_id)
        except Exception:
            logger.warning("Could not read the status of %s", card.app_id, exc_info=True)
            return card
        return card.model_copy(update=update)

    @router.get("/_local/apps")
    async def listed() -> list[AppLink]:
        try:
            links = await service.list_links()
        except BridgeError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return [await overlaid(link) for link in links]

    @router.get("/_local/apps/available")
    async def available() -> list[AppCandidate]:
        try:
            return await service.available()
        except BridgeError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.post("/_local/apps", status_code=201)
    async def link(body: LinkRequest, request: Request) -> AppLink:
        try:
            card = await service.link(body, str(request.base_url), _token(request))
        except BridgeError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return await overlaid(card)

    @router.delete("/_local/apps/{app_id}", status_code=204)
    async def unlink(app_id: AppId, request: Request) -> Response:
        try:
            await service.unlink(app_id, str(request.base_url), _token(request))
        except BridgeError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    if isinstance(service, AppFolders):
        watched = service

        @router.get("/_local/apps/{app_id}/folders")
        async def folders(app_id: AppId) -> Folders:
            try:
                return await watched.folders(app_id)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.post("/_local/apps/{app_id}/folders")
        async def add_folder(app_id: AppId, body: FolderRequest) -> Folders:
            try:
                return await watched.add_folder(app_id, body)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.post("/_local/apps/{app_id}/folders/remove")
        async def remove_folder(app_id: AppId, body: FolderRequest) -> Folders:
            try:
                return await watched.remove_folder(app_id, body)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

    if isinstance(service, Connectors):
        connectors = service

        @router.get("/_local/connectors")
        async def offered() -> list[ConnectorOffer]:
            try:
                return await connectors.connectors()
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.get("/_local/connectors/downloads")
        async def downloads() -> DownloadState:
            try:
                return await connectors.connector_downloads()
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.post("/_local/connectors/{app_id}", status_code=201)
        async def add(app_id: AppId) -> ConnectorOffer:
            try:
                return await connectors.add_connector(app_id)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.delete("/_local/connectors/{app_id}", status_code=204)
        async def remove(app_id: AppId) -> Response:
            try:
                await connectors.remove_connector(app_id)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            return Response(status_code=204, headers={"Cache-Control": "no-store"})

        @router.get("/_local/connectors/{app_id}/account")
        async def account(app_id: AppId) -> AccountStatus:
            try:
                return await connectors.account(app_id)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.post("/_local/connectors/{app_id}/account", status_code=202)
        async def connect(app_id: AppId, body: AccountRequest) -> AccountStatus:
            # The bridge opens Google's sign-in in the system browser and keeps the tokens.
            try:
                return await connectors.connect_account(app_id, body)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        @router.delete("/_local/connectors/{app_id}/account")
        async def cancel(app_id: AppId) -> AccountStatus:
            # Stops a sign-in Google refused and will never call back from (#658).
            try:
                return await connectors.cancel_account(app_id)
            except BridgeError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

    return router


def _token(request: Request) -> str:
    # The existing authentication dependency has already validated this owner credential.
    return request.headers.get("authorization", "").partition(" ")[2]
