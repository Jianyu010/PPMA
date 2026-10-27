"""The contract's single error shape and its machine-readable codes (docs/contract.md §8).

Every endpoint returns errors as ``ErrorResponse``; the ``error`` field is one of the code
constants below. Codes are extensible (ADR-0024): a client treats an unknown code by its HTTP
status. Validation failures are translated to ``ErrorResponse`` server-side, so the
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
"""A request failed contract validation (422), including a malformed ``Last-Event-ID``."""

BAD_REQUEST = "bad_request"
"""The request could not be read (400); also any other 4xx without a code of its own."""

METHOD_NOT_ALLOWED = "method_not_allowed"
"""The route exists but not with this HTTP method (405)."""

CONFLICT = "conflict"
"""The request is valid but the target's state no longer allows it: a question already
answered or closed, a filter already lifted, a connector still linked (409)."""

PAYLOAD_TOO_LARGE = "payload_too_large"
"""The request body, or one of its files, is over the route's size limit (413)."""

UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
"""The body's media type, or an attached file's kind, is not one the route reads (415)."""

INTERNAL = "internal_error"
"""The server failed in a way it reports as an error response (500, or any other 5xx without a
code of its own)."""

UNAVAILABLE = "unavailable"
"""A dependency the request needs is unavailable right now, e.g. the OS credential store
(503). Retrying later may succeed."""

TIMEOUT = "timeout"
"""The server gave up waiting within the request's bound, e.g. ``/_local/settle`` (504)."""


class ErrorResponse(ContractModel):
    """The single error body returned by every endpoint (docs/contract.md §8)."""

    error: NonEmptyStr = Field(description="Machine-readable error code.")
    detail: str = Field(description="Human-readable detail.")
    ids: list[str] = Field(
        default_factory=list, description="Offending message ids, when relevant."
    )
