"""Auth for the API: the owner token, principals and the two authenticators (ADR-0030).

v0 has two principals: the **owner** of the install (one per install, holding the per-install
owner token) and an **app** (holding a token minted for its app id, bound to its ``source.app``).
``Authenticator`` is the port the API depends on; ``bootstrap`` wires one:

- ``DevTokenAuth`` (default, ``--auth dev``): any non-empty token is accepted as a ``DEV``
  principal that is the owner and every app at once, so app repositories keep developing against
  ``ppma serve --profile fake``.
- ``StrictAuth`` (``--auth strict``): the owner token, or an app token the Core has committed and
  not revoked; anything else is ``None`` (401).

``owner_token()`` reads the owner token: ``PPMA_OWNER_TOKEN`` if set, else
``~/.config/ppma/setup-token``, created owner-only (0600) on first use. It is the same file the
local settings routes use (PR #325's ``X-PPMA-Setup-Token``).
"""

import hmac
import os
import secrets
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

OWNER_TOKEN_ENV = "PPMA_OWNER_TOKEN"
"""Environment variable that, when set, is the owner token (the file is then not touched)."""

OWNER_TOKEN_PATH = Path("~/.config/ppma/setup-token")
"""Where the per-install owner token lives (expanded at read time)."""

MIN_OWNER_TOKEN = 32
"""Shortest owner token accepted, in characters."""

CredentialLookup = Callable[[str], Awaitable[str | None]]
"""Resolves an app token to its app id from the Core's committed records (``None``: unknown)."""


class Role(StrEnum):
    """Who a bearer token speaks for."""

    DEV = "dev"
    OWNER = "owner"
    APP = "app"


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller of one request."""

    role: Role
    app: str | None = None

    @property
    def is_owner(self) -> bool:
        """Whether the caller may use owner-only routes (dev auth is the owner)."""
        return self.role in (Role.OWNER, Role.DEV)

    def may_act_as(self, app: str) -> bool:
        """Whether the caller may post as, stream for or update the manifest of ``app``."""
        return self.role is Role.DEV or (self.role is Role.APP and self.app == app)

    @property
    def source_app(self) -> str | None:
        """The ``source.app`` every message from this caller must carry (``None``: unbound)."""
        return self.app if self.role is Role.APP else None


class Authenticator(Protocol):
    """Checks a bearer token and returns its principal, or ``None`` when rejected."""

    async def check(self, token: str | None, credentials: CredentialLookup) -> Principal | None:
        """``credentials`` reads app tokens from the Core's committed records."""
        ...


class DevTokenAuth:
    """Development auth: any non-empty token is the owner and every app."""

    async def check(self, token: str | None, credentials: CredentialLookup) -> Principal | None:
        return Principal(Role.DEV) if token else None


class StrictAuth:
    """The owner token, or a committed, unrevoked app token (ADR-0030)."""

    def __init__(self, owner_token: str) -> None:
        if len(owner_token) < MIN_OWNER_TOKEN:
            raise ValueError(f"the owner token must be at least {MIN_OWNER_TOKEN} characters")
        self._owner = owner_token.encode("utf-8")

    async def check(self, token: str | None, credentials: CredentialLookup) -> Principal | None:
        if not token:
            return None
        if hmac.compare_digest(token.encode("utf-8"), self._owner):
            return Principal(Role.OWNER)
        app = await credentials(token)
        return Principal(Role.APP, app=app) if app is not None else None


def owner_token(path: Path | None = None) -> str:
    """The install's owner token: ``PPMA_OWNER_TOKEN``, else the setup-token file.

    The file (default ``~/.config/ppma/setup-token``) is created with a fresh random token and
    mode 0600 when missing. An existing file must be a regular file owned by this user and not
    readable by others, and hold at least ``MIN_OWNER_TOKEN`` characters; otherwise this raises
    ``RuntimeError`` rather than trust it.
    """
    from_env = os.environ.get(OWNER_TOKEN_ENV)
    if from_env:
        if len(from_env.strip()) < MIN_OWNER_TOKEN:
            raise RuntimeError(f"{OWNER_TOKEN_ENV} must be at least {MIN_OWNER_TOKEN} characters")
        return from_env.strip()
    target = (path or OWNER_TOKEN_PATH).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError:
        pass
    else:
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(secrets.token_urlsafe(32) + "\n")
        except Exception:
            target.unlink(missing_ok=True)
            raise
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"owner token {target} must be a regular file")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise RuntimeError(f"owner token {target} must be owner-only (0600)")
    token = target.read_text(encoding="ascii").strip()
    if len(token) < MIN_OWNER_TOKEN:
        raise RuntimeError(f"owner token {target} is too short")
    return token
