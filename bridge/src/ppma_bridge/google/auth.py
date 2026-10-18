"""Refresh Google credentials inside Bridge; no token or provider error body leaves this module."""

import asyncio
import time
from collections.abc import Callable
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ppma_bridge.google.transport import UNREACHABLE_STATUSES, google_transport
from ppma_bridge.vault import Vault, VaultError

TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


UNREACHABLE = (
    "PPMA could not reach Google (oauth2.googleapis.com) to refresh access. It tries again on the"
    " next call; if it keeps failing and your network needs a proxy, turn on the system proxy or"
    " set PPMA_GOOGLE_PROXY."
)


class AuthorizationError(Exception):
    """A safe upstream-disconnected reason; no raw response or credential input."""


class GoogleCredentials(BaseModel):
    """Only explicitly authorized test accounts are admitted before flow policy exists."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)
    access_token: SecretStr = Field(min_length=1)
    refresh_token: SecretStr = Field(min_length=1)
    client_id: SecretStr = Field(min_length=1)
    client_secret: SecretStr = Field(min_length=1)
    expires_at: float = Field(ge=0)
    scopes: list[str] = Field(min_length=1)
    test_account: Literal[True]

    def stored(self) -> dict[str, Any]:
        """Explicit secret serialization is confined to the encrypted vault writer."""
        return {
            **self.model_dump(
                exclude={"access_token", "refresh_token", "client_id", "client_secret"}
            ),
            **{
                name: getattr(self, name).get_secret_value()
                for name in ("access_token", "refresh_token", "client_id", "client_secret")
            },
        }

    def require_scope(self, scope: str) -> None:
        """Reject a broader Gmail grant before retaining or using the credential."""
        if scope not in self.scopes:
            raise ValueError("scope missing")
        if scope == GMAIL_SCOPE and any(
            value == "https://mail.google.com/"
            or ("/auth/gmail." in value and value != GMAIL_SCOPE)
            for value in self.scopes
        ):
            raise ValueError("Gmail must be read-only")


class GoogleAuth:
    """One serialized refresh per account; persist the new credential before using it."""

    def __init__(
        self,
        vault: Vault,
        account: str,
        scope: str,
        *,
        clock: Callable[[], float] = time.time,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.vault = vault
        self.account = account
        self.scope = scope
        self.clock = clock
        self.transport = transport
        self._lock = asyncio.Lock()

    def credentials(self) -> GoogleCredentials:
        try:
            credential = GoogleCredentials.model_validate(self.vault.get(self.account))
            credential.require_scope(self.scope)
            return credential
        except (ValueError, VaultError) as exc:
            raise AuthorizationError(
                "Authorize a Google test account with the connector's required scope."
            ) from exc

    async def token(self, *, force: bool = False) -> str:
        """Called by the connector HTTP transport only; never included in an event or outcome."""
        async with self._lock:
            credential = self.credentials()
            if not force and credential.expires_at > self.clock() + 60:
                return credential.access_token.get_secret_value()
            try:
                async with httpx.AsyncClient(
                    trust_env=False,
                    timeout=15,
                    follow_redirects=False,
                    transport=self.transport
                    if self.transport is not None
                    else google_transport(TOKEN_URL),
                ) as client:
                    response = await client.post(
                        TOKEN_URL,
                        data={
                            "grant_type": "refresh_token",
                            "refresh_token": credential.refresh_token.get_secret_value(),
                            "client_id": credential.client_id.get_secret_value(),
                            "client_secret": credential.client_secret.get_secret_value(),
                        },
                    )
                if response.status_code in UNREACHABLE_STATUSES:
                    raise AuthorizationError(UNREACHABLE)
                if response.status_code != 200:
                    raise AuthorizationError(
                        "Google authorization expired or was revoked; authorize again."
                    )
                data = response.json()
                granted = data.get("scope", " ".join(credential.scopes))
                if not isinstance(granted, str):
                    raise ValueError("invalid scopes")
                updated = GoogleCredentials.model_validate(
                    {
                        **credential.stored(),
                        "access_token": data["access_token"],
                        "refresh_token": data.get(
                            "refresh_token", credential.refresh_token.get_secret_value()
                        ),
                        "expires_at": self.clock() + float(data["expires_in"]),
                        "scopes": granted.split(),
                    }
                )
                updated.require_scope(self.scope)
                self.vault.put(self.account, updated.stored())
                return updated.access_token.get_secret_value()
            except httpx.TransportError as exc:
                raise AuthorizationError(UNREACHABLE) from exc
            except (httpx.HTTPError, ValueError, KeyError, TypeError, VaultError) as exc:
                raise AuthorizationError("Google authorization could not be refreshed.") from exc
