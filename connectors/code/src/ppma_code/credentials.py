"""The GitHub tokens: the OS keyring, or a test/owner environment override (PPMA#430).

The user's token lives in the keyring under service ``ppma-code``, account ``github``; the
optional acting token of PPMA's own GitHub account (#126, ADR-0039 point 7) under account
``github-acting``. Neither is ever written to a plaintext file or logged.
``PPMA_CODE_GITHUB_TOKEN`` and ``PPMA_CODE_ACTING_TOKEN`` take precedence so the tests and the
owner's live check can run without touching the keyring.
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
ACTING_ACCOUNT = "github-acting"
ACTING_ENV = "PPMA_CODE_ACTING_TOKEN"


def _where(acting: bool) -> tuple[str, str]:
    return (ACTING_ACCOUNT, ACTING_ENV) if acting else (ACCOUNT, ENV)


def get_token(*, acting: bool = False) -> str | None:
    """The configured token: the environment override first, else the keyring; ``None`` if unset.
    ``acting`` names PPMA's own account's token instead of the user's."""
    account, env = _where(acting)
    from_env = os.environ.get(env)
    if from_env:
        return from_env
    try:
        return keyring.get_password(SERVICE, account)
    except KeyringError as exc:
        logger.warning("No usable keyring backend (%s); running local-only.", type(exc).__name__)
        return None


def set_token(token: str, *, acting: bool = False) -> None:
    """Save ``token`` in the keyring."""
    keyring.set_password(SERVICE, _where(acting)[0], token)


def forget_token(*, acting: bool = False) -> None:
    """Delete the saved token if one is there; nothing to do otherwise."""
    with suppress(KeyringError):
        keyring.delete_password(SERVICE, _where(acting)[0])
