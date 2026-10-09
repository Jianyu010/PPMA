"""ULID identifiers: the ``Ulid`` field type and a dependency-free generator.

Message ids are ULIDs (docs/contract.md §3). A ULID is a 128-bit value — a 48-bit
millisecond timestamp followed by 80 random bits — encoded as 26 Crockford base32
characters. Lexicographic order follows time order, so ids sort by creation time.
"""

import secrets
from datetime import UTC, datetime
from typing import Annotated

from pydantic import Field

ULID_PATTERN = r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$"
"""Crockford base32 (no I, L, O, U), uppercase, 26 chars; first char 0-7 (48-bit timestamp)."""

Ulid = Annotated[str, Field(pattern=ULID_PATTERN)]
"""A ULID string. Producer-generated; doubles as an idempotency key."""

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode(value: int, length: int) -> str:
    encoded: list[str] = []
    for _ in range(length):
        encoded.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    encoded.reverse()
    return "".join(encoded)


def new_ulid(now: datetime | None = None) -> str:
    """Generate a ULID from ``now`` (or the current time), in pure Python.

    The 48-bit millisecond timestamp sits in the most-significant bits, so ids
    lexicographically sort by creation time across distinct milliseconds.
    """
    if now is None:
        now = datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime (UTC)")
    timestamp_ms = int(now.timestamp() * 1000)
    return _encode((timestamp_ms << 80) | secrets.randbits(80), 26)
