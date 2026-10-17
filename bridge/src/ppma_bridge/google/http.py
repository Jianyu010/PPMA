"""Token-bearing transport restricted to Google or a loopback fake upstream."""

import json
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.transport import google_transport


class Tokens(Protocol):
    """Only the upstream transport can ask for an access token."""

    async def token(self, *, force: bool = False) -> str: ...


class ProviderError(Exception):
    """A bounded public diagnostic, never a raw Google response or token-bearing URL."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


class GoogleHTTP:
    """Each connector selects its own API root; credentials never follow redirects."""

    def __init__(
        self,
        base_url: str,
        tokens: Tokens,
        *,
        api_path: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        real = parts.scheme == "https" and parts.hostname in {
            "www.googleapis.com",
            "gmail.googleapis.com",
        }
        fake = parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"}
        if (
            not (real or fake)
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.path.rstrip("/") != api_path
        ):
            raise ValueError("Google credentials require an official API or loopback fake upstream")
        if fake and not getattr(tokens, "allows_loopback", False):
            raise ValueError("Loopback upstreams require an explicitly injected fake token source")
        if real and parts.port not in {None, 443}:
            raise ValueError("Google APIs must use the standard HTTPS port")
        self.base_url = base_url.rstrip("/")
        self.tokens = tokens
        self.transport = transport

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One bounded request; refresh once on 401, using the same provider idempotency key."""
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=20,
                transport=self.transport
                if self.transport is not None
                else google_transport(self.base_url),
            ) as client:
                for force in (False, True):
                    token = await self.tokens.token(force=force)
                    async with client.stream(
                        method,
                        self.base_url + path,
                        params=params,
                        json=body,
                        headers={"Authorization": f"Bearer {token}"},
                    ) as response:
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(content) + len(chunk) > 10 * 1024 * 1024:
                                raise ProviderError(502, "Google API response exceeded the limit.")
                            content.extend(chunk)
                    if response.status_code != 401:
                        break
            if response.status_code in {401, 403}:
                raise AuthorizationError(
                    "Google access was denied; check authorization and account permissions."
                )
            if not response.is_success:
                raise ProviderError(
                    response.status_code, f"Google API unavailable (HTTP {response.status_code})."
                )
            result = json.loads(content)
            if not isinstance(result, dict):
                raise ValueError("expected object")
            return result
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(
                502, "Google API is unreachable or returned an invalid response."
            ) from exc
