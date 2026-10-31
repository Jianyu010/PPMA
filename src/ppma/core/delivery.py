"""Committed records of outbound deliveries (#1826, ADR-0049).

A delivery is state, not a log line: the owner's confirmation, the target it names and what the
target established survive a restart, and a retried request reads the same record instead of
writing to GitHub twice. Records live under ``deliveries/`` in the owner's space and are written
only through the Core's one commit seam (AGENTS.md invariants 3 and 9).

The id is derived from the dispatch and the target, so the same confirmed request always names
the same record. The value is JSON: the patch itself stays in the file store and is never copied
into state.
"""

import hashlib
from collections.abc import Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ppma.core.surface.entry import AwareUtc

__all__ = [
    "DELIVERY_PREFIX",
    "MAX_COMMIT_CHARS",
    "MAX_PROMOTION_HEAD_CHARS",
    "MAX_PROMOTION_KIND_CHARS",
    "MAX_URL_CHARS",
    "DeliveryRecord",
    "DeliveryState",
    "PromotionState",
    "delivery_id",
    "delivery_key",
    "parse_delivery_record",
]

DELIVERY_PREFIX = "deliveries/"
"""Every committed delivery record starts with this key prefix."""

MAX_TITLE_CHARS = 256
"""The most characters a pull request title may hold."""
MAX_BODY_CHARS = 60_000
"""The most characters the owner's delivery body may hold."""
MAX_ERROR_CHARS = 1_000
"""The most characters of a target's refusal that is kept on the record."""
MAX_PROMOTION_KIND_CHARS = 64
"""The most characters of a target's word for its withheld state."""
MAX_PROMOTION_HEAD_CHARS = 128
"""The most characters of the published revision a promotion binds."""
MAX_URL_CHARS = 2_000
"""The most characters of a target URL the record holds."""
MAX_COMMIT_CHARS = 64
"""The most characters of the revision a delivery published."""

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class DeliveryState(StrEnum):
    """Where one confirmed delivery stands."""

    REQUESTED = "requested"
    """The owner confirmed it; the target has not answered yet, or a retry is in flight."""
    SUCCEEDED = "succeeded"
    """The target established the delivery; the record names its URL and commit."""
    FAILED = "failed"
    """The target refused or failed; the owner may request it again."""


class PromotionState(StrEnum):
    """Where the activation of a withheld publication stands (#2211).

    A delivery and its promotion are separate facts: a failed promotion leaves the delivery
    succeeded, because the artifact is published either way and the owner can retry activation.
    """

    NONE = "none"
    """The target published something active; there is nothing to activate."""
    PENDING = "pending"
    """The owner's policy asks, so the record waits for the owner's explicit promotion."""
    PROMOTED = "promoted"
    """The target verified the publication is active."""
    FAILED = "failed"
    """The target refused the promotion, or could not verify it; the owner may retry."""
    SKIPPED = "skipped"
    """The owner's policy is never: the publication stays withheld."""


class DeliveryRecord(BaseModel):
    """One delivery attempt series: owner confirmation, target outcome, and its provenance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_id: str = Field(min_length=1, max_length=64)
    space: str = Field(min_length=1, max_length=200)
    dispatch_id: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=512)
    repository: str | None = Field(default=None, min_length=3, max_length=300)
    branch: str = Field(min_length=1, max_length=255)
    base: str = Field(min_length=7, max_length=64, pattern=r"^[0-9a-f]+$")
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    body: str = Field(default="", max_length=MAX_BODY_CHARS)
    state: DeliveryState
    attempts: int = Field(default=0, ge=0)
    retryable: bool = False
    url: str | None = Field(default=None, max_length=MAX_URL_CHARS)
    commit: str | None = Field(default=None, max_length=MAX_COMMIT_CHARS)
    error: str | None = Field(default=None, max_length=MAX_ERROR_CHARS)
    created_at: AwareUtc
    updated_at: AwareUtc
    requested_via: Literal["unknown", "owner_api", "feed_confirmation"] = "unknown"
    command_id: str | None = None
    decision_id: str | None = None
    patch_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    update_of: str | None = None
    expected_head: str | None = Field(default=None, pattern=r"^[0-9a-f]{40,64}$")
    update_url: str | None = None
    promotion: PromotionState = PromotionState.NONE
    """Whether a withheld publication was activated, and how far that got (#2211)."""
    promotion_kind: str | None = Field(
        default=None, min_length=1, max_length=MAX_PROMOTION_KIND_CHARS
    )
    """The target's word for the inactive state (``draft``), as its receipt reported it."""
    promotion_head: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_PROMOTION_HEAD_CHARS,
        pattern=r"^[0-9A-Za-z][0-9A-Za-z._:-]*$",
    )
    """The published revision a promotion must verify; never a later one.

    One opaque token, not a commit: a target without git binds a version or a document revision.
    """
    promotion_url: str | None = Field(default=None, max_length=MAX_URL_CHARS)
    """Where the withheld publication lives, when the receipt's URL does not name it."""
    promotion_error: str | None = Field(default=None, max_length=MAX_ERROR_CHARS)
    promotion_at: AwareUtc | None = None

    @model_validator(mode="after")
    def _outcome_is_consistent(self) -> "DeliveryRecord":
        """A state names its evidence: success has a URL, failure has a reason."""
        if self.state is DeliveryState.SUCCEEDED and not self.url:
            raise ValueError("a succeeded delivery needs its target URL")
        if self.state is DeliveryState.FAILED and not self.error:
            raise ValueError("a failed delivery needs its reason")
        if self.state is not DeliveryState.SUCCEEDED and (self.url or self.commit):
            raise ValueError("only a succeeded delivery carries a URL or commit")
        if self.promotion is not PromotionState.NONE and self.state is not DeliveryState.SUCCEEDED:
            raise ValueError("only a succeeded delivery can carry a promotion")
        if self.promotion is PromotionState.NONE and (
            self.promotion_kind or self.promotion_head or self.promotion_url
        ):
            raise ValueError("only a withheld publication carries its kind, head or URL")
        if self.promotion is PromotionState.PROMOTED and self.promotion_at is None:
            raise ValueError("a promoted delivery needs the time it was promoted")
        if self.promotion is PromotionState.FAILED and not self.promotion_error:
            raise ValueError("a failed promotion needs its reason")
        if self.promotion is not PromotionState.FAILED and self.promotion_error:
            raise ValueError("only a failed promotion carries an error")
        return self


def delivery_key(delivery_id: str) -> str:
    """``deliveries/<delivery_id>``."""
    return f"{DELIVERY_PREFIX}{delivery_id}"


def delivery_id(dispatch_id: str, target: str) -> str:
    """The stable delivery id for one dispatch and target.

    Derived like a command id (``core.commit.command_id``): the dispatch's ULID timestamp prefix
    plus a SHA-256 entropy from the pair. Repeating a confirmed request therefore names the same
    record and a crash between the external write and its state commit retries into it.
    """
    digest = hashlib.sha256(f"{dispatch_id}\x00{target}".encode()).digest()
    entropy = int.from_bytes(digest[:10], "big")
    chars: list[str] = []
    for _ in range(16):
        chars.append(_CROCKFORD[entropy & 0x1F])
        entropy >>= 5
    chars.reverse()
    prefix = dispatch_id[:10] if _ulid_prefix(dispatch_id) else "0000000000"
    return f"{prefix}{''.join(chars)}"


def _ulid_prefix(value: str) -> bool:
    return len(value) >= 10 and all(char in _CROCKFORD for char in value[:10])


def parse_delivery_record(key: str, value: Mapping[str, object]) -> DeliveryRecord:
    """Parse one stored record, refusing a key that names another delivery."""
    if not key.startswith(DELIVERY_PREFIX):
        raise ValueError(f"not a delivery record key: {key!r}")
    record = DeliveryRecord.model_validate(value)
    if delivery_key(record.delivery_id) != key:
        raise ValueError("delivery record does not match its key")
    return record
