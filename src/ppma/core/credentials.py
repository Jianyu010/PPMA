"""App credentials as committed state: mint, rotate, revoke, look up (ADR-0030 decision 3, 6).

An app token is a random secret bound to one app id. The Core keeps only its SHA-256 hash, as one
record per token under ``credentials/tokens/<hash>`` in ``SYSTEM_SPACE``, committed through the
``Committer`` like a manifest (invariant 3). A record carries the app, when it was issued, an
optional end of validity (a rotation's grace period) and an optional revocation time. Lookups read
the committed records, so a rotation or a revocation survives a restart.
"""

import asyncio
import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ppma.core.commit import Committer
from ppma.core.decisions import Delta
from ppma.core.records import SYSTEM_SPACE, manifest_key
from ppma.storage.ports.read import StateReader

ROTATION_GRACE = timedelta(minutes=5)
"""How long a planned rotation keeps the previous tokens valid, so a bridge swaps without loss."""

CREDENTIALS_PREFIX = "credentials/tokens/"
"""Prefix, in ``SYSTEM_SPACE``, of one record per app token (keyed by the token's hash)."""

TOKEN_PREFIX = "ppma_app_"
"""Every app token starts with this, so a leaked one is recognisable (secret scanners)."""


def token_hash(token: str) -> str:
    """The hex SHA-256 of ``token``: what the Core stores and looks up (tokens are random)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _key(digest: str) -> str:
    return f"{CREDENTIALS_PREFIX}{digest}"


@dataclass(frozen=True, slots=True)
class Issued:
    """A minted token, returned once to the owner."""

    app: str
    token: str
    issued_at: datetime
    previous_valid_until: datetime | None


@dataclass(frozen=True, slots=True)
class Revoked:
    """How many valid tokens of ``app`` a revocation ended."""

    app: str
    revoked: int
    revoked_at: datetime


def _valid(value: dict[str, Any], now: datetime) -> bool:
    if value.get("revoked_at") is not None:
        return False
    until = value.get("valid_until")
    return until is None or now < datetime.fromisoformat(until)


class Credentials:
    """Mints, rotates and revokes app tokens; resolves a token to its app."""

    def __init__(
        self,
        committer: Committer,
        state: StateReader,
        *,
        clock: Callable[[], datetime],
        grace: timedelta = ROTATION_GRACE,
    ) -> None:
        self._committer = committer
        self._state = state
        self._clock = clock
        self._grace = grace
        self._lock = asyncio.Lock()

    async def _live(self, app: str, now: datetime) -> list[tuple[str, dict[str, Any]]]:
        records = await self._state.list(SYSTEM_SPACE, prefix=CREDENTIALS_PREFIX)
        return [
            (record.key, dict(record.value))
            for record in records
            if record.value.get("app") == app and _valid(dict(record.value), now)
        ]

    async def issue(self, app: str, *, revoke_previous: bool) -> Issued:
        """Mint a token for a registered ``app``; end the previous ones now or after the grace.

        Raises ``LookupError`` when ``app`` has no registered manifest.
        """
        async with self._lock:
            if await self._state.get(SYSTEM_SPACE, manifest_key(app)) is None:
                raise LookupError(f"app {app!r} has no registered manifest")
            now = self._clock()
            token = TOKEN_PREFIX + secrets.token_urlsafe(32)
            ends = now if revoke_previous else now + self._grace
            deltas = [
                Delta(key=key, value=_ended(value, now=now, ends=ends, revoke=revoke_previous))
                for key, value in await self._live(app, now)
            ]
            previous_valid_until = ends if deltas and not revoke_previous else None
            deltas.append(
                Delta(
                    key=_key(token_hash(token)),
                    value={
                        "app": app,
                        "issued_at": now.isoformat(),
                        "valid_until": None,
                        "revoked_at": None,
                    },
                )
            )
            await self._committer.commit_system(deltas, trigger=f"credential:{app}")
            return Issued(
                app=app, token=token, issued_at=now, previous_valid_until=previous_valid_until
            )

    async def revoke(self, app: str) -> Revoked:
        """Revoke every still-valid token of ``app`` at once."""
        async with self._lock:
            now = self._clock()
            deltas = [
                Delta(key=key, value=value | {"revoked_at": now.isoformat()})
                for key, value in await self._live(app, now)
            ]
            if deltas:
                await self._committer.commit_system(deltas, trigger=f"credential:{app}")
            return Revoked(app=app, revoked=len(deltas), revoked_at=now)

    async def app_for(self, token: str) -> str | None:
        """The app a still-valid ``token`` is bound to, or ``None``."""
        if not token:
            return None
        record = await self._state.get(SYSTEM_SPACE, _key(token_hash(token)))
        if record is None or not _valid(dict(record.value), self._clock()):
            return None
        app = record.value.get("app")
        return app if isinstance(app, str) else None


def _ended(value: dict[str, Any], *, now: datetime, ends: datetime, revoke: bool) -> dict[str, Any]:
    """A previous token's record after a rotation: revoked now, or valid until ``ends``."""
    if revoke:
        return value | {"revoked_at": now.isoformat()}
    return value | {"valid_until": _earlier(value.get("valid_until"), ends)}


def _earlier(current: str | None, ends: datetime) -> str:
    """Keep an earlier end of validity (a rotation never extends an older token's grace)."""
    if current is not None and datetime.fromisoformat(current) < ends:
        return current
    return ends.isoformat()
