"""Deterministic ULIDs for one demo take: demo-clock milliseconds plus a monotonic counter.

``new_ulid`` mixes wall time with 80 random bits, so two identical takes would record different
ids, and stores that list by key (``ORDER BY key``) would order same-millisecond records at random.
A take instead derives each id from the demo clock and a per-take counter: identical takes record
identical ids, and key order is creation order. Ids stay unique and valid ULIDs.
"""

from collections.abc import Callable
from datetime import datetime

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_COUNTER_BITS = 80


class SequentialIds:
    """A callable id factory: ``ulid(clock ms, counter)``, strictly increasing within a take."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._counter = 0
        self._last = -1

    def __call__(self) -> str:
        self._counter += 1
        milliseconds = int(self._clock().timestamp() * 1000)
        value = (milliseconds << _COUNTER_BITS) | self._counter
        # Never sort before an earlier id, even across the one permitted initial rewind.
        value = max(value, self._last + 1)
        self._last = value
        digits = []
        for _ in range(26):
            digits.append(_CROCKFORD[value & 0x1F])
            value >>= 5
        return "".join(reversed(digits))
