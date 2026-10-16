"""The contract's single error shape and its machine-readable codes (docs/contract.md §8).

Every endpoint returns errors as ``ErrorResponse``; the ``error`` field is one of the code
constants below. Validation failures are translated to ``ErrorResponse`` server-side, so the
published spec never exposes framework validation errors.
"""

from pydantic import Field

from ppma_contracts.base import ContractModel, NonEmptyStr

COMMANDS_NOT_ACCEPTED = "commands_not_accepted"
"""A batch contained a ``kind: command`` message; the whole batch was rejected (422)."""

SPACE_MISMATCH = "space_mismatch"
"""A message's ``space`` disagrees with the request path's ``{space}`` (422)."""

APP_MISMATCH = "app_mismatch"
"""A manifest's ``app`` disagrees with the request path's ``{app}`` (422)."""

NOT_FOUND = "not_found"
"""The referenced view, dispatch or decision does not exist (404)."""

UNAUTHORIZED = "unauthorized"
"""Missing, invalid or revoked bearer token (401)."""

FORBIDDEN = "forbidden"
"""The token is valid but not for this: another app's ``source.app`` or stream, an owner-only
route called with an app token, or app traffic sent with the owner token (403, ADR-0030)."""

VALIDATION = "validation_error"
"""A request failed contract validation (422)."""


class ErrorResponse(ContractModel):
    """The single error body returned by every endpoint (docs/contract.md §8)."""

    error: NonEmptyStr = Field(description="Machine-readable error code.")
    detail: str = Field(description="Human-readable detail.")
    ids: list[str] = Field(
        default_factory=list, description="Offending message ids, when relevant."
    )
