"""Deterministic ULIDs for one demo take: demo-clock milliseconds plus a monotonic counter.

``new_ulid`` mixes wall time with 80 random bits, so two identical takes would record different
ids, and stores that list by key (``ORDER BY key``) would order same-millisecond records at random.
A take instead derives each id from the demo clock and a per-take counter: identical takes record
identical ids, and key order is creation order. Ids stay unique and valid ULIDs.

``POST /_demo/reset`` restarts the clock and the counter in the same process, so a take after a
reset would otherwise repeat the previous take's ids, and a suite app that stayed up across a
PPMA-only reset would discard its new commands as duplicates (at-most-once). The take's
``generation`` (0 for the first take of a process, +1 per reset) therefore fills the top bits of
the counter field: generation 0 records exactly the ids a fresh process always did, so takes from
fresh processes stay identical, while every later in-process take has ids of its own.
"""

from collections.abc import Callable
from datetime import datetime

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_COUNTER_BITS = 80
_GENERATION_SHIFT = 64
"""The counter keeps the low 64 bits; the take generation takes the 16 above them."""


class SequentialIds:
    """A callable id factory: ``ulid(clock ms, counter)``, strictly increasing within a take."""

    def __init__(self, clock: Callable[[], datetime], *, generation: int = 0) -> None:
        self._clock = clock
        # 65,536 resets in one process before a generation's ids could recur.
        self._generation = (generation % (1 << (_COUNTER_BITS - _GENERATION_SHIFT))) << (
            _GENERATION_SHIFT
        )
        self._counter = 0
        self._last = -1

    def __call__(self) -> str:
        self._counter += 1
        milliseconds = int(self._clock().timestamp() * 1000)
        value = (milliseconds << _COUNTER_BITS) | self._generation | self._counter
        # Never sort before an earlier id, even across the one permitted initial rewind.
        value = max(value, self._last + 1)
        self._last = value
        digits = []
        for _ in range(26):
            digits.append(_CROCKFORD[value & 0x1F])
            value >>= 5
        return "".join(reversed(digits))
