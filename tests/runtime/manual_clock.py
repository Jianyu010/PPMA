"""A hand-moved clock for tests: ``now``, a virtual ``sleep`` and ``advance_seconds``.

A move wakes due sleepers one at a time in deadline order, setting ``now`` to each deadline and
yielding to the loop so the woken work runs at its own instant, then lands on the target.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

START = datetime(2026, 10, 13, 6, 0, tzinfo=UTC)

_YIELDS = 50
"""Loop iterations a move yields after each wake-up so the woken work can finish."""


@dataclass(slots=True)
class ManualClock:
    """Frozen until a test moves it."""

    start: datetime = START
    _now: datetime = field(init=False)
    _waiters: list[tuple[datetime, int, asyncio.Future[None]]] = field(default_factory=list)
    _sequence: int = 0

    def __post_init__(self) -> None:
        self._now = self.start

    def now(self) -> datetime:
        return self._now

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sequence += 1
        waiter = (self._now + timedelta(seconds=seconds), self._sequence, future)
        self._waiters.append(waiter)
        try:
            await future
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    async def advance_seconds(self, seconds: float) -> None:
        target = self._now + timedelta(seconds=seconds)
        while True:
            due = [waiter for waiter in self._waiters if waiter[0] <= target]
            if not due:
                break
            waiter = min(due, key=lambda item: (item[0], item[1]))
            self._waiters.remove(waiter)
            self._now = max(self._now, waiter[0])
            if not waiter[2].done():
                waiter[2].set_result(None)
            for _ in range(_YIELDS):
                await asyncio.sleep(0)
        self._now = target
        for _ in range(_YIELDS):
            await asyncio.sleep(0)
