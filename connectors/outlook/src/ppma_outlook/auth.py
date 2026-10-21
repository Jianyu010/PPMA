"""Microsoft sign-in: the device-code flow, and tokens that refresh from the OS keyring.

The user signs in once — ``ppma-outlook --login`` runs the device-code flow — and the connector
refreshes on its own after that. The refresh token lives in the OS keyring under service
``ppma-outlook``, account ``graph``, and never reaches PPMA or a plaintext file (PPMA#411; the
App SDK's vault is the host's, and a standalone connector leaves it alone, ADR-0037).
``PPMA_OUTLOOK_TOKEN`` takes precedence as a ready access token, so the tests and the owner's
live check can run without touching the keyring. The app (a public client: no secret) is named
by ``PPMA_OUTLOOK_CLIENT_ID``.
"""

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import keyring
from keyring.errors import KeyringError

logger = logging.getLogger(__name__)

AUTHORITY = "https://login.microsoftonline.com/common"
"""The tenant endpoint that signs in both work and personal accounts."""
SCOPES = "offline_access Calendars.ReadWrite Tasks.ReadWrite"
"""Delegated rights: read and write Calendar and To Do; nothing else."""
SERVICE = "ppma-outlook"
ACCOUNT = "graph"
ENV = "PPMA_OUTLOOK_TOKEN"
CLIENT_ID_ENV = "PPMA_OUTLOOK_CLIENT_ID"
CLIENT_ID = ""
"""The registered public app's id, set by ``PPMA_OUTLOOK_CLIENT_ID`` until the connector ships
its own registration."""
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
LOGIN_TIMEOUT = 900.0
"""Seconds the user has to finish signing in at the verification page."""
EXPIRY_MARGIN = timedelta(seconds=60)
"""Refresh this early, so a token served is never one Graph just rejected."""
HTTP_TIMEOUT = 20.0


class AuthError(Exception):
    """Sign-in or token refresh failed; the message is safe to show (no token text)."""


@dataclass(frozen=True)
class Tokens:
    """One access token, the refresh token that follows it, and when the access expires."""

    access: str
    refresh: str
    expires_at: datetime


def client_id() -> str:
    """The public app's client id: the environment override, else the registered constant."""
    return os.environ.get(CLIENT_ID_ENV, CLIENT_ID)


def get_refresh_token() -> str | None:
    """The saved refresh token, or ``None``; an unusable keyring is logged, not fatal."""
    try:
        return keyring.get_password(SERVICE, ACCOUNT)
    except KeyringError as exc:
        logger.warning(
            "No usable keyring backend (%s); sign-in cannot be saved.", type(exc).__name__
        )
        return None


def save_refresh_token(token: str) -> None:
    """Save ``token`` in the keyring; a new refresh token replaces the used one on rotation."""
    keyring.set_password(SERVICE, ACCOUNT, token)


def forget_refresh_token() -> None:
    """Delete the saved token if one is there; nothing to do otherwise."""
    with suppress(KeyringError):
        keyring.delete_password(SERVICE, ACCOUNT)


async def _form(
    url: str, data: dict[str, str], *, transport: httpx.AsyncBaseTransport | None
) -> tuple[int, dict[str, Any]]:
    """One form POST to the identity endpoint; ``(status, body)``, errors as :class:`AuthError`."""
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, transport=transport) as http:
            response = await http.post(url, data=data)
    except httpx.HTTPError as exc:
        raise AuthError(f"Microsoft sign-in is unreachable ({type(exc).__name__}).") from exc
    try:
        body = response.json() if response.content else {}
    except ValueError as exc:
        raise AuthError("Microsoft sign-in returned an unreadable answer.") from exc
    return response.status_code, body


def _tokens(body: dict[str, Any], now: datetime) -> Tokens:
    """A token pair from a token-endpoint answer; the refresh token may be absent on override."""
    return Tokens(
        access=str(body["access_token"]),
        refresh=str(body.get("refresh_token", "")),
        expires_at=now + timedelta(seconds=int(body.get("expires_in", 3600))),
    )


async def device_login(
    tell: Callable[[str], None], *, transport: httpx.AsyncBaseTransport | None = None
) -> Tokens:
    """Run the device-code flow and save the refresh token; ``tell`` shows the user what to do."""
    identifier = client_id()
    if not identifier:
        raise AuthError(
            "No Microsoft app is configured for the connector; set PPMA_OUTLOOK_CLIENT_ID "
            "to the registered public app's id."
        )
    status, body = await _form(
        f"{AUTHORITY}/oauth2/v2.0/devicecode",
        {"client_id": identifier, "scope": SCOPES},
        transport=transport,
    )
    if status != 200:
        raise AuthError(f"Microsoft refused to start the sign-in ({status}).")
    tell(str(body.get("message", "Sign in at Microsoft to link Outlook.")))
    interval = max(0.0, float(body.get("interval", 5)))
    waited = 0.0
    while True:
        status, answer = await _form(
            f"{AUTHORITY}/oauth2/v2.0/token",
            {
                "client_id": identifier,
                "grant_type": DEVICE_GRANT,
                "device_code": str(body["device_code"]),
                "scope": SCOPES,
            },
            transport=transport,
        )
        if status == 200:
            now = datetime.now(UTC)
            tokens = _tokens(answer, now)
            if tokens.refresh:
                save_refresh_token(tokens.refresh)
            return tokens
        error = str(answer.get("error", "unknown"))
        if error == "authorization_pending":
            pass
        elif error == "slow_down":
            interval += 5.0
        elif error == "authorization_declined":
            raise AuthError("The sign-in was declined.")
        elif error == "expired_token":
            raise AuthError("The sign-in code expired; start again.")
        else:
            raise AuthError(f"Microsoft sign-in failed ({error}).")
        if waited >= LOGIN_TIMEOUT:
            raise AuthError("The sign-in timed out; start again.")
        await asyncio.sleep(interval)
        waited += max(interval, 0.1)


class TokenSource:
    """Yields a valid access token, refreshing the cached one before it expires.

    ``PPMA_OUTLOOK_TOKEN`` (an access token) short-circuits everything, for tests and the
    owner's live check. A refresh rotates the stored token: Microsoft invalidates a used
    refresh token, so the new one is saved the moment it arrives. Refreshes are serialized
    (the poll and a command can ask at once): two racing refreshes would spend the same
    single-use token, and the loser's failure would delete the winner's saved sign-in.
    """

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._tokens: Tokens | None = None
        self._refresh_lock = asyncio.Lock()

    async def token(self) -> str:
        """A bearer token for Graph, or :class:`AuthError` when there is no sign-in to use."""
        override = os.environ.get(ENV)
        if override:
            return override
        async with self._refresh_lock:
            if self._tokens is None or self._clock() >= self._tokens.expires_at - EXPIRY_MARGIN:
                self._tokens = await self._refresh()
            return self._tokens.access

    async def _refresh(self) -> Tokens:
        refresh_token = get_refresh_token()
        if refresh_token is None:
            raise AuthError("The connector is not signed in; run `ppma-outlook --login`.")
        identifier = client_id()
        status, body = await _form(
            f"{AUTHORITY}/oauth2/v2.0/token",
            {
                "client_id": identifier,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": SCOPES,
            },
            transport=self._transport,
        )
        if status == 200:
            tokens = _tokens(body, self._clock())
            if tokens.refresh:
                save_refresh_token(tokens.refresh)
            return tokens
        if str(body.get("error", "")) == "invalid_grant":
            # Only a refused token means the sign-in is dead. An outage or a busy endpoint
            # must not delete a token that still works; the next poll retries with it.
            forget_refresh_token()
            raise AuthError("The saved sign-in expired; run `ppma-outlook --login` again.")
        raise AuthError(
            f"Microsoft sign-in could not refresh ({str(body.get('error', '')) or status})."
        )
