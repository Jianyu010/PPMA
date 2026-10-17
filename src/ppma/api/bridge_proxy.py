"""Bounded, authenticated HTTP proxy to the separate local Bridge host."""

from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import TypeAdapter

from ppma.api.app_links import AppCandidate, AppLink, LinkRequest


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
    """Only the four explicit management operations; no arbitrary upstream proxy."""

    def __init__(
        self,
        endpoint: Callable[[], Awaitable[tuple[str, str]]],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.transport = transport

    async def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        ppma_url: str = "",
        owner: str = "",
    ) -> Any:
        url, key = await self.endpoint()
        headers = {"Authorization": f"Bearer {key}"}
        if owner:
            headers["X-PPMA-Owner-Token"] = owner
            headers["X-PPMA-URL"] = local_url(ppma_url)
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=10,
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
        except ValueError as exc:
            raise BridgeError("Bridge returned an invalid link.") from exc

    async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
        # App ids are validated by the GUI route before they enter a URL path.
        await self._request("DELETE", f"/apps/{app_id}", ppma_url=ppma_url, owner=owner)
