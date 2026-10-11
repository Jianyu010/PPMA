"""Virtual, controllable clock for the ``demo`` profile (PPMA#54; demo plan §8 core 1).

The demo director owns time: the clock freezes between advances, and every component that timestamps
or waits (commits, ledger/state stores, command-expiry timers, dispatch budgets, fake adapters)
reads it, so "the sim" drives expiry and scheduled work instead of wall time.

Time policy (also documented in ``docs/contract.md`` §11):

- ``now`` is always timezone-aware UTC. Naive input is rejected; aware offsets normalize to UTC.
- Forward moves (``advance_seconds >= 0`` or ``set`` to a later instant) are always allowed.
- **Exactly one initial rewind** is allowed: the director may set the clock back from the
  deterministic default to the history date, before recorded activity, any move or sleeper.
  After that, any backward move is rejected; a new take needs
  ``POST /_demo/reset``.

Waiters are ``(target, future)`` pairs; a move to ``t`` resolves every waiter whose ``target <= t``
exactly once. Cancellation removes the waiter, so a cancelled expiry or dispatch task never leaves a
stale sleeper behind. All methods are synchronous between check and mutation, so the clock is
async-safe within one event loop (no ``await`` divides a decision).
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

DEFAULT_DEMO_START = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)
"""The deterministic instant every fresh take starts at (demo plan §9)."""


class ClockRewindError(ValueError):
    """A backward ``set`` after the one permitted initial rewind, or with a sleeper waiting."""


def _aware(now: datetime) -> datetime:
    """Return ``now`` as timezone-aware UTC, rejecting naive values."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("demo clock needs a timezone-aware timestamp")
    return now.astimezone(UTC)


@dataclass(slots=True, eq=False)
class _Waiter:
    """One pending virtual ``sleep``: a target instant and the future it resolves."""

    target: datetime
    future: asyncio.Future[None]


class DemoClock:
    """A shared, director-controlled UTC clock with virtual ``sleep`` (PPMA#54)."""

    def __init__(self, *, start: datetime = DEFAULT_DEMO_START) -> None:
        self._now = _aware(start)
        self._waiters: set[_Waiter] = set()
        self._moved = False

    def seal(self) -> None:
        """Disallow initial rewind once a take has recorded activity."""
        self._moved = True

    def now(self) -> datetime:
        """The current sim instant (timezone-aware UTC)."""
        return self._now

    async def sleep(self, seconds: float) -> None:
        """Wait until sim time has passed ``seconds``; wake when a move reaches the target."""
        if seconds <= 0:
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiter = _Waiter(target=self._now + timedelta(seconds=seconds), future=future)
        self._waiters.add(waiter)
        try:
            await future
        finally:
            self._waiters.discard(waiter)

    def set(self, now: datetime) -> None:
        """Jump to ``now``. Backward only for the one initial rewind, before activity."""
        target = _aware(now)
        if target == self._now:
            return
        if target < self._now and (self._moved or self._waiters):
            raise ClockRewindError(
                "demo clock cannot move backwards once a take has activity; reset instead"
            )
        self._now = target
        self._moved = True
        self._wake_due()

    def advance_seconds(self, seconds: float) -> None:
        """Move forward by ``seconds`` (rejecting negatives) and wake everything now due."""
        if seconds < 0:
            raise ValueError("advance_seconds must not be negative")
        if seconds == 0:
            return
        self._now += timedelta(seconds=seconds)
        self._moved = True
        self._wake_due()

    def _wake_due(self) -> None:
        """Resolve every waiter whose target the clock has reached, exactly once."""
        due = [waiter for waiter in self._waiters if waiter.target <= self._now]
        for waiter in due:
            self._waiters.discard(waiter)
            if not waiter.future.done():
                waiter.future.set_result(None)
