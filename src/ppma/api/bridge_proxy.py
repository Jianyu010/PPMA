"""Bounded, authenticated HTTP proxy to the separate local Bridge host."""

from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import TypeAdapter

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


def local_url(value: str) -> str:
    """Reject non-loopback destinations before forwarding an owner credential."""
    try:
        parts = urlsplit(value)
        port = parts.port or 80
        if (
            parts.scheme != "http"
            or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            raise ValueError("nonlocal URL")
    except ValueError as exc:
        raise BridgeError("Bridge management requires a local HTTP address.", 422) from exc
    host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{port}"


class BridgeError(Exception):
    """A credential-free proxy error safe for the local GUI."""

    def __init__(self, detail: str, status: int = 502) -> None:
        super().__init__(detail)
        self.status = status


class BridgeProxy:
    """Only the explicit management operations; no arbitrary upstream proxy."""

    def __init__(
        self,
        endpoint: Callable[[], Awaitable[tuple[str, str]]],
        *,
        running: Callable[[], Awaitable[tuple[str, str] | None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.running = running
        """The Bridge's address only if it is already up; reads that must not start it use it."""
        self.transport = transport

    async def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        ppma_url: str = "",
        owner: str = "",
        timeout: float = 10,
        endpoint: tuple[str, str] | None = None,
    ) -> Any:
        url, key = endpoint or await self.endpoint()
        headers = {"Authorization": f"Bearer {key}"}
        if owner:
            headers["X-PPMA-Owner-Token"] = owner
            headers["X-PPMA-URL"] = local_url(ppma_url)
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                transport=self.transport,
            ) as client:
                response = await client.request(
                    method, local_url(url) + path, headers=headers, json=body
                )
            if not response.is_success:
                # The daemon is not a source of browser-visible exception text or secrets.
                raise BridgeError("Bridge refused the management operation.", response.status_code)
            return response.json() if response.content else None
        except (httpx.HTTPError, ValueError) as exc:
            raise BridgeError("Bridge is unavailable or returned an invalid response.") from exc

    async def available(self) -> list[AppCandidate]:
        try:
            return TypeAdapter(list[AppCandidate]).validate_python(
                await self._request("GET", "/apps/available")
            )
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid candidate list.") from exc

    async def list_links(self) -> list[AppLink]:
        try:
            return TypeAdapter(list[AppLink]).validate_python(await self._request("GET", "/apps"))
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid link list.") from exc

    async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink:
        try:
            return AppLink.model_validate(
                await self._request(
                    "POST",
                    "/apps",
                    selection.model_dump(mode="json"),
                    ppma_url=ppma_url,
                    owner=owner,
                )
            )
        except BridgeError as exc:
            # Only reinterpret a refusal actually returned by the Bridge, not
            # this proxy's own transport, URL-validation or discovery errors.
            if str(exc) == "Bridge refused the management operation.":
                raise _said(exc, LINK_REFUSED) from exc
            raise
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid link.") from exc

    async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
        # App ids are validated by the GUI route before they enter a URL path.
        await self._request("DELETE", f"/apps/{app_id}", ppma_url=ppma_url, owner=owner)

    async def folders(self, app_id: str) -> Folders:
        try:
            return Folders.model_validate(await self._request("GET", f"/apps/{app_id}/folders"))
        except BridgeError as exc:
            raise _said(exc, FOLDERS_REFUSED) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid folder list.") from exc

    async def add_folder(self, app_id: str, folder: FolderRequest) -> Folders:
        return await self._edit_folders(f"/apps/{app_id}/folders", folder, ADD_FOLDER_REFUSED)

    async def remove_folder(self, app_id: str, folder: FolderRequest) -> Folders:
        return await self._edit_folders(
            f"/apps/{app_id}/folders/remove", folder, REMOVE_FOLDER_REFUSED
        )

    async def _edit_folders(
        self, path: str, folder: FolderRequest, refused: dict[int, str]
    ) -> Folders:
        # The path travels in the body: it never lands in a URL or an access log.
        try:
            return Folders.model_validate(
                await self._request("POST", path, folder.model_dump(mode="json"))
            )
        except BridgeError as exc:
            raise _said(exc, {**FOLDERS_REFUSED, **refused}) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid folder list.") from exc

    async def confirmations(self) -> list[PendingConfirmation]:
        """Linked apps' pending confirmations, for the Feed (#1650); none while no Bridge runs.

        Read on every Feed refresh, so it never starts the Bridge: no Bridge, no linked app
        running, nothing waiting.
        """
        endpoint = await self.running() if self.running is not None else None
        if endpoint is None:
            return []
        try:
            return TypeAdapter(list[PendingConfirmation]).validate_python(
                await self._request(
                    "GET", "/confirmations", timeout=CONFIRMATIONS_TIMEOUT_S, endpoint=endpoint
                )
            )
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid confirmation list.") from exc

    async def confirm(
        self, app_id: str, command_id: str, answer: ConfirmationAnswer
    ) -> ConfirmationResult:
        """The owner's answer to one app's confirmation; the app records the outcome."""
        try:
            return ConfirmationResult.model_validate(
                await self._request(
                    "POST",
                    f"/apps/{app_id}/confirmations/{command_id}",
                    answer.model_dump(mode="json"),
                )
            )
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid answer.") from exc

    async def connectors(self) -> list[ConnectorOffer]:
        try:
            return TypeAdapter(list[ConnectorOffer]).validate_python(
                await self._request("GET", "/connectors", timeout=DOWNLOAD_TIMEOUT_S)
            )
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid connector list.") from exc

    async def connector_downloads(self) -> DownloadState:
        try:
            return DownloadState.model_validate(
                await self._request("GET", "/connectors/downloads", timeout=DOWNLOAD_TIMEOUT_S)
            )
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid download state.") from exc

    async def add_connector(self, app_id: str) -> ConnectorOffer:
        # App ids are validated by the GUI route before they enter a URL path.
        try:
            return ConnectorOffer.model_validate(
                await self._request("POST", f"/connectors/{app_id}", timeout=DOWNLOAD_TIMEOUT_S)
            )
        except BridgeError as exc:
            raise _said(exc, ADD_REFUSED) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid connector.") from exc

    async def remove_connector(self, app_id: str) -> None:
        try:
            await self._request("DELETE", f"/connectors/{app_id}")
        except BridgeError as exc:
            raise _said(exc, REMOVE_REFUSED) from exc

    async def account(self, app_id: str) -> AccountStatus:
        try:
            return _signin_page(
                AccountStatus.model_validate(
                    await self._request("GET", f"/connectors/{app_id}/account")
                )
            )
        except BridgeError as exc:
            raise _said(exc, ACCOUNT_REFUSED) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid account status.") from exc

    async def connect_account(self, app_id: str, request: AccountRequest) -> AccountStatus:
        # Returns as soon as the sign-in has started; the GUI reads its status until it ends.
        try:
            return _signin_page(
                AccountStatus.model_validate(
                    await self._request(
                        "POST", f"/connectors/{app_id}/account", request.model_dump(mode="json")
                    )
                )
            )
        except BridgeError as exc:
            raise _said(exc, ACCOUNT_REFUSED) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid account status.") from exc

    async def cancel_account(self, app_id: str) -> AccountStatus:
        try:
            return _signin_page(
                AccountStatus.model_validate(
                    await self._request("DELETE", f"/connectors/{app_id}/account")
                )
            )
        except BridgeError as exc:
            raise _said(exc, ACCOUNT_REFUSED) from exc
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid account status.") from exc


def _signin_page(status: AccountStatus) -> AccountStatus:
    """The GUI links only Google's own sign-in page, never another address the daemon names."""
    if status.url is not None and not status.url.startswith(GOOGLE_SIGNIN):
        status.url = None
    return status


GOOGLE_SIGNIN = "https://accounts.google.com/"


# Listing and adding may read this install's release from GitHub (#543): a signed index, a wheel.
DOWNLOAD_TIMEOUT_S = 120.0
CONFIRMATIONS_TIMEOUT_S = 3.0
"""The Feed reads apps' confirmations on every refresh: a slow bridge must not hold it up."""

# The daemon's own text never reaches the browser, so each refusal the GUI can meet has its own.
# Linking by address still requires the App's authenticated discovery record.
# Never relay the Bridge's response body: it can contain a URL or credentials.
LINK_REFUSED = {
    404: (
        "No PPMA-compatible App was discovered at that address. Start the App with "
        "PPMA_LINK_MODE=bridge, using the same PPMA_NATIVE_DIR as PPMA, then try again."
    ),
    422: "Invalid local App address or pairing descriptor. Use the address announced by the App.",
    401: "PPMA's Bridge management credential was rejected. Restart PPMA and its Bridge.",
    403: "The Bridge rejected this management request. Use PPMA's local app-linking screen.",
    502: (
        "The App pairing handshake failed. Check that the App is running and registered "
        "with the Bridge, then try again."
    ),
}
ADD_REFUSED = {
    404: "This install does not ship that connector.",
    409: "This connector can't be added to this PPMA; its listing says why.",
    424: "The downloaded connector did not verify against this release, so it was not added.",
    503: "PPMA could not download this connector now; try again later.",
}
REMOVE_REFUSED = {
    404: "That connector was not added here.",
    409: "Unlink this connector before removing it.",
    423: "A sign-in to this connector is still running. Cancel it, then remove the connector.",
}

ACCOUNT_REFUSED = {
    404: "Add this connector before connecting its account.",
    409: "Signing in to this connector is already under way.",
    422: "Choose the OAuth client file Google offers for a Desktop app (a .json file).",
    503: "The bridge could not open its credential vault. Unlock the system keychain and retry.",
}


FOLDERS_REFUSED = {
    404: "This app has no folders PPMA can change.",
    503: "The app is not running. Start it, then try again.",
}
ADD_FOLDER_REFUSED = {422: "That folder is not a Git work tree (it has no .git)."}
REMOVE_FOLDER_REFUSED = {
    404: "That folder is not watched.",
    409: "Keep at least one repository; unlink the app to stop watching.",
}


def _said(exc: BridgeError, known: dict[int, str]) -> BridgeError:
    detail = known.get(exc.status)
    return BridgeError(detail, exc.status) if detail is not None else exc
