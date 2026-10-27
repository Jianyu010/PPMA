"""The Feishu/Lark app credentials: the OS keyring, or a test/owner environment override.

A Feishu app is registered once in the provider's developer console; the connector needs its
``app_id`` and ``app_secret`` to mint a tenant access token. Both live in the keyring under
service ``ppma-feishu`` and are never written to a plaintext file, logged, or sent to PPMA.
``PPMA_FEISHU_APP_ID`` and ``PPMA_FEISHU_APP_SECRET`` take precedence so tests and the owner's
live check run without touching the keyring.
"""

import logging
import os
from contextlib import suppress
from dataclasses import dataclass
from typing import Self

import keyring
from keyring.errors import KeyringError

logger = logging.getLogger(__name__)

SERVICE = "ppma-feishu"
APP_ID_ACCOUNT = "app-id"
APP_SECRET_ACCOUNT = "app-secret"
APP_ID_ENV = "PPMA_FEISHU_APP_ID"
APP_SECRET_ENV = "PPMA_FEISHU_APP_SECRET"


@dataclass(frozen=True)
class Credentials:
    """One Feishu app's identity; ``repr`` never shows the secret."""

    app_id: str
    app_secret: str

    def __repr__(self) -> str:
        """Name the app, never the secret."""
        return f"Credentials(app_id={self.app_id!r}, app_secret='***')"

    @classmethod
    def parse(cls, app_id: str | None, app_secret: str | None) -> Self | None:
        """Both fields, or nothing: half an app identity is never used."""
        if not app_id or not app_secret:
            return None
        return cls(app_id=app_id.strip(), app_secret=app_secret.strip())


def _stored(account: str) -> str | None:
    """One keyring entry as stored; the environment override does not apply here."""
    try:
        return keyring.get_password(SERVICE, account)
    except KeyringError as exc:
        logger.warning("No usable keyring backend (%s); no app credentials.", type(exc).__name__)
        return None


def _read(account: str, env: str) -> str | None:
    from_env = os.environ.get(env)
    if from_env:
        return from_env
    return _stored(account)


def stored() -> tuple[str | None, str | None]:
    """The two keyring halves as they are, without the env override or the both-or-nothing rule.

    ``--set-app-id`` and ``--set-app-secret`` run as separate commands against a fresh keyring;
    each must preserve the other half already saved. ``get()`` cannot do that: it returns
    ``None`` until both halves exist.
    """
    return _stored(APP_ID_ACCOUNT), _stored(APP_SECRET_ACCOUNT)


def get() -> Credentials | None:
    """The configured app identity, or ``None`` when the connector is not set up yet."""
    return Credentials.parse(
        _read(APP_ID_ACCOUNT, APP_ID_ENV), _read(APP_SECRET_ACCOUNT, APP_SECRET_ENV)
    )


def save(app_id: str, app_secret: str) -> None:
    """Save an app identity in the keyring; the caller has already read it from a private input."""
    keyring.set_password(SERVICE, APP_ID_ACCOUNT, app_id.strip())
    keyring.set_password(SERVICE, APP_SECRET_ACCOUNT, app_secret.strip())


def forget() -> None:
    """Delete the saved identity if one is there; nothing to do otherwise."""
    for account in (APP_ID_ACCOUNT, APP_SECRET_ACCOUNT):
        with suppress(KeyringError):
            keyring.delete_password(SERVICE, account)
