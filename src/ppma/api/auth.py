"""Development auth for the API (docs/contract.md §8; Phase 2 plan decision 7).

v0 auth is a static per-app bearer token, development only (real auth is an open question). The
``Authenticator`` protocol is the port the API depends on; ``DevTokenAuth`` accepts any non-empty
token so app repositories can develop against ``ppma serve --profile fake`` without a real identity
system.
"""

from typing import Protocol


class Authenticator(Protocol):
    """Checks a bearer token and returns a principal id, or ``None`` when rejected."""

    def check(self, token: str | None) -> str | None: ...


class DevTokenAuth:
    """Development auth: any non-empty token is accepted and becomes the principal."""

    def check(self, token: str | None) -> str | None:
        return token or None
