"""The GitHub token: the OS keyring, or a test/owner environment override (PPMA#430).

The token lives in the keyring under service ``ppma-code``, account ``github``; it is never
written to a plaintext file and never logged. ``PPMA_CODE_GITHUB_TOKEN`` takes precedence so the
tests and the owner's live check can run without touching the keyring.
"""

import logging
import os
from contextlib import suppress

import keyring
from keyring.errors import KeyringError

logger = logging.getLogger(__name__)

SERVICE = "ppma-code"
ACCOUNT = "github"
ENV = "PPMA_CODE_GITHUB_TOKEN"


def get_token() -> str | None:
    """The configured token: the environment override first, else the keyring; ``None`` if unset."""
    from_env = os.environ.get(ENV)
    if from_env:
        return from_env
    try:
        return keyring.get_password(SERVICE, ACCOUNT)
    except KeyringError as exc:
        logger.warning("No usable keyring backend (%s); running local-only.", type(exc).__name__)
        return None


def set_token(token: str) -> None:
    """Save ``token`` in the keyring."""
    keyring.set_password(SERVICE, ACCOUNT, token)


def forget_token() -> None:
    """Delete the saved token if one is there; nothing to do otherwise."""
    with suppress(KeyringError):
        keyring.delete_password(SERVICE, ACCOUNT)
