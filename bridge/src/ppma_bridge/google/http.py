"""Token-bearing transport restricted to Google or a loopback fake upstream."""

import json
import re
from collections.abc import Mapping, Sequence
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


SERVICES = {
    "gmail.googleapis.com": "Gmail API",
    "calendar-json.googleapis.com": "Google Calendar API",
}
"""APIs a connector calls, by the service name Google's error metadata gives."""

DISABLED_REASONS = frozenset({"SERVICE_DISABLED", "accessNotConfigured"})


class ServiceDisabledError(AuthorizationError):
    """The API is off in the OAuth client's Cloud project: no sign-in can help, enabling it does.

    The message is built from fixed text, an allowlisted service and a numeric project id; no
    other part of Google's response leaves this module.
    """


RATE_LIMIT_REASONS = frozenset(
    {"RATE_LIMIT_EXCEEDED", "rateLimitExceeded", "userRateLimitExceeded"}
)
"""Google answers a per-user rate limit with a 403 carrying one of these, as well as a 429."""


def _reasons(content: bytes) -> tuple[set[Any], list[dict[str, Any]]]:
    """The reasons and ``ErrorInfo`` details of a Google error body; empty when unreadable."""
    try:
        error = json.loads(content).get("error", {})
        details = [d for d in error.get("details", []) if isinstance(d, dict)]
        reasons = {d.get("reason") for d in details} | {
            e.get("reason") for e in error.get("errors", []) if isinstance(e, dict)
        }
    except (ValueError, AttributeError, TypeError):
        return set(), []
    return reasons, details


def rate_limited(content: bytes) -> bool:
    """Whether a 403 is Google's rate limit, which backs off like a 429 (#747)."""
    return bool(_reasons(content)[0] & RATE_LIMIT_REASONS)


def service_disabled(content: bytes) -> ServiceDisabledError | None:
    """The actionable reason of a 403 that says the API is not enabled, else ``None``."""
    reasons, details = _reasons(content)
    if not reasons & DISABLED_REASONS:
        return None
    metadata: dict[str, Any] = next(
        (d["metadata"] for d in details if isinstance(d.get("metadata"), dict)), {}
    )
    api = SERVICES.get(str(metadata.get("service", "")), "the connector's Google API")
    project = re.fullmatch(r"projects/(\d{1,20})", str(metadata.get("consumer", "")))
    where = f"Google Cloud project {project.group(1)}" if project else "your Google Cloud project"
    return ServiceDisabledError(
        f"The {api} is not enabled in {where}, the one your OAuth client belongs to. Enable it"
        " in Google Cloud Console (APIs & Services → Library); PPMA tries again on its own, a"
        " few minutes after."
    )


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
        params: Mapping[str, str | int | Sequence[str | int]] | None = None,
        body: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """One bounded request; refresh once on 401, using the same provider idempotency key.

        ``headers`` adds conditional or representation headers (an ``If-Match`` etag); the
        bearer token is always this transport's own.
        """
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
                        headers={**(headers or {}), "Authorization": f"Bearer {token}"},
                    ) as response:
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(content) + len(chunk) > 10 * 1024 * 1024:
                                raise ProviderError(502, "Google API response exceeded the limit.")
                            content.extend(chunk)
                    if response.status_code != 401:
                        break
            if response.status_code == 403 and (disabled := service_disabled(bytes(content))):
                raise disabled
            if response.status_code == 403 and rate_limited(bytes(content)):
                raise ProviderError(429, "Google rate limit reached (HTTP 403).")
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
