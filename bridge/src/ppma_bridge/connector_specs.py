"""Host configuration and connector definitions; no account credentials in configuration."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ppma_bridge.google.http import GoogleHTTP, ProviderError
from ppma_bridge.sdk import AppRuntime
from ppma_contracts.manifest import AppManifest


class IncompleteSync(ProviderError):
    """Healthy page progress with retained bad records; keep polling at the normal interval."""

    def __init__(self, reason: str, *, status: int = 502) -> None:
        super().__init__(status, reason)


class Sensor(Protocol):
    """Polling and webhooks both request this same cursor-based synchronization."""

    async def sync(self) -> bool: ...


class ConnectorSpec(BaseModel):
    """Connector account metadata; a vault name replaces credential material."""

    model_config = ConfigDict(frozen=True)
    account: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    # Test-only authorization is a Google policy, not a generic host requirement.
    test_account: bool = Field(default=False, strict=True)
    poll_interval: float = Field(default=30, ge=1, le=3600)
    api_url: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class ConnectorDefinition:
    """A registration, not a domain branch in the host or in PPMA."""

    manifest: Callable[[], AppManifest]
    scope: str
    api_path: str
    api_url: str
    build: Callable[[AppRuntime, GoogleHTTP, dict[str, Any]], Sensor]


def oauth_account(name: str, app: str) -> str:
    """Keep provider credentials in a different vault namespace from north App tokens."""
    digest = hashlib.sha256(f"{app}:{name}".encode()).hexdigest()[:56]
    return f"oauth-{digest}"
