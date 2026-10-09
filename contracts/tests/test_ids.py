"""Tests for ULID generation (ppma_contracts.ids)."""

import re
from datetime import UTC, datetime

import pytest

from ppma_contracts.ids import ULID_PATTERN, new_ulid

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _decode(prefix: str) -> int:
    value = 0
    for char in prefix:
        value = (value << 5) | _CROCKFORD.index(char)
    return value


def test_ulid_matches_pattern() -> None:
    assert re.fullmatch(ULID_PATTERN, new_ulid()) is not None


def test_ulids_are_unique() -> None:
    assert len({new_ulid() for _ in range(1000)}) == 1000


def test_ulids_order_by_timestamp() -> None:
    earlier = new_ulid(datetime(2026, 10, 9, 0, 0, 0, tzinfo=UTC))
    later = new_ulid(datetime(2026, 10, 9, 0, 0, 0, 1000, tzinfo=UTC))
    assert earlier < later


def test_timestamp_prefix_decodes_to_milliseconds() -> None:
    ts = datetime(2026, 10, 9, 4, 30, 15, 123000, tzinfo=UTC)
    ulid = new_ulid(ts)
    assert _decode(ulid[:10]) == int(ts.timestamp() * 1000)


def test_default_timestamp_is_now() -> None:
    before = datetime.now(UTC)
    ulid = new_ulid()
    after = datetime.now(UTC)
    ms = _decode(ulid[:10])
    assert int(before.timestamp() * 1000) <= ms <= int(after.timestamp() * 1000)


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        new_ulid(datetime(2026, 10, 9, 0, 0, 0))
