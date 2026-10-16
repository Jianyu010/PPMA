"""App credentials: the owner mints, rotates and revokes app tokens (docs/contract.md §8).

ADR-0030: an app token is bound to one app id; every message posted with it must carry that
``source.app``. ``POST /v0/apps/{app}/token`` (owner only) returns a token once; PPMA keeps only
a hash. Calling it again rotates: the previous tokens stay valid for a short grace period, or
stop at once with ``revoke_previous``. ``DELETE /v0/apps/{app}/token`` (owner only) revokes every
token of the app.
"""

from pydantic import Field

from ppma_contracts.base import AppId, ContractModel, NonEmptyStr, UtcDatetime


class AppTokenRequest(ContractModel):
    """Body of ``POST /v0/apps/{app}/token``."""

    revoke_previous: bool = Field(
        default=False,
        description=(
            "Invalidate the app's previous tokens at once (a lost or leaked token) instead of "
            "keeping them valid for the rotation grace period."
        ),
    )


class AppToken(ContractModel):
    """A freshly minted app token. It is returned once; PPMA stores only its hash."""

    app: AppId
    token: NonEmptyStr = Field(description="Bearer token bound to ``app``. Shown only once.")
    issued_at: UtcDatetime
    previous_valid_until: UtcDatetime | None = Field(
        default=None,
        description=(
            "Until when the app's previous tokens stay valid (the rotation grace period); "
            "absent when there were none or ``revoke_previous`` ended them at once."
        ),
    )


class AppTokenRevocation(ContractModel):
    """Result of ``DELETE /v0/apps/{app}/token``: every token of the app is invalid."""

    app: AppId
    revoked: int = Field(ge=0, description="How many still-valid tokens were revoked.")
    revoked_at: UtcDatetime
