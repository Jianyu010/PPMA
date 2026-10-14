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

Waiters are ``(target, sequence, future)``. A move steps through deadlines in ``(target,
sequence)`` order: for each due waiter it sets ``now`` to that waiter's target, wakes it, and lets
the woken work run until the take is quiescent (bounded), before waking the next. The clock then
lands on the final target. Work woken at 07:00 therefore runs at 07:00 even when one move jumps a
day, and timers it schedules within the move fire in order too. Cancellation removes the waiter,
so a cancelled expiry or dispatch task never leaves a stale sleeper behind. Moves are serialized.

Before it moves, a move lets the current instant's work finish: it waits until the take has been
quiet for ``lead_in`` wall seconds (bounded), so an app's event posted just before the move is
recorded at the instant it was sent, not somewhere inside the jump. While a move steps, the apps
already live at its destination: ``horizon()`` reports it, so the Core never issues a command an
app could only see after its deadline.
"""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_DEMO_START = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)
"""The deterministic instant every fresh take starts at (demo plan §9)."""

SETTLE_TIMEOUT_S = 5.0
"""Wall-clock bound on waiting for one step's woken work to go quiet (built-in/replay default)."""

LIVE_SETTLE_TIMEOUT_S = 600.0
"""The settle bound for a live model (``--inference llm|record``): one trigger is many calls."""

Busy = Callable[[Callable[["asyncio.Task[Any]"], bool]], bool]
"""Reports outstanding non-parked work, given the clock's ``parked`` predicate."""


class SettleTimeoutError(TimeoutError):
    """A drain did not reach quiescence within its bound (the take cannot be called settled)."""


class ClockRewindError(ValueError):
    """A backward ``set`` after the one permitted initial rewind, or with a sleeper waiting."""


def _aware(now: datetime) -> datetime:
    """Return ``now`` as timezone-aware UTC, rejecting naive values."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("demo clock needs a timezone-aware timestamp")
    return now.astimezone(UTC)


@dataclass(slots=True, eq=False)
class _Waiter:
    """One pending virtual ``sleep``: a target instant, its order and the future it resolves."""

    target: datetime
    sequence: int
    future: asyncio.Future[None]
    task: "asyncio.Task[Any] | None"


class DemoClock:
    """A shared, director-controlled UTC clock with virtual ``sleep`` (PPMA#54)."""

    def __init__(
        self, *, start: datetime = DEFAULT_DEMO_START, settle_timeout: float = SETTLE_TIMEOUT_S
    ) -> None:
        self._now = _aware(start)
        self._waiters: list[_Waiter] = []
        self._sequence = 0
        self._moved = False
        self._busy: Busy = lambda parked: False
        self._lead_in = 0.0
        self._destination: datetime | None = None
        self._pending: datetime | None = None
        self._settle_timeout = settle_timeout
        self._unsettled = 0
        self._drain_scope: Callable[[], AbstractContextManager[None]] = nullcontext
        self._lock = asyncio.Lock()

    @property
    def settle_timeout(self) -> float:
        """Wall seconds one settle wait may last before the move gives up (``--settle-timeout``)."""
        return self._settle_timeout

    @property
    def unsettled(self) -> int:
        """How many settle waits gave up this take; non-zero means its ledger order is not firm."""
        return self._unsettled

    def seal(self) -> None:
        """Disallow initial rewind once a take has recorded activity."""
        self._moved = True

    def bind(
        self,
        busy: Busy,
        *,
        lead_in: float = 0.0,
        drain_scope: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> None:
        """Report the take's outstanding work, so a move waits for woken work to finish.

        ``lead_in`` is how long (wall seconds) the take must be quiet before a move starts.
        ``drain_scope`` wraps a :meth:`drain`: while it is open the take stops waiting for further
        inbound traffic (the caller has said everything it will send is already admitted).
        """
        self._busy = busy
        self._lead_in = lead_in
        if drain_scope is not None:
            self._drain_scope = drain_scope

    def now(self) -> datetime:
        """The current sim instant (timezone-aware UTC)."""
        return self._now

    def horizon(self) -> datetime:
        """The earliest sim instant an app can see what PPMA does now: a move's destination."""
        return self._now if self._destination is None else max(self._now, self._destination)

    def answer_horizon(self) -> datetime:
        """The instant a command's deadline is judged against when waiting for its answer.

        A move that is about to jump past a command's ``expires_at`` must not wait for an app
        that never answers it: the expiry timer records the silence during the move. The target
        is known from the request, before the lead-in wait and before any step.
        """
        return self._now if self._pending is None else max(self._now, self._pending)

    def parked(self, task: "asyncio.Task[Any]") -> bool:
        """Whether ``task`` is waiting on this clock (so it is idle until a move wakes it)."""
        return any(waiter.task is task for waiter in self._waiters)

    async def sleep(self, seconds: float) -> None:
        """Wait until sim time has passed ``seconds``; wake when a move reaches the target."""
        if seconds <= 0:
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sequence += 1
        waiter = _Waiter(
            self._now + timedelta(seconds=seconds), self._sequence, future, asyncio.current_task()
        )
        self._waiters.append(waiter)
        try:
            await future
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    async def set(self, now: datetime) -> None:
        """Move to ``now``. Backward only for the one initial rewind, before activity."""
        target = _aware(now)
        async with self._lock:
            if target == self._now:
                return
            self._pending = target
            try:
                await self._settle(None, hold=self._lead_in)  # the current instant's work first
                if target < self._now and (self._moved or self._waiters):
                    raise ClockRewindError(
                        "demo clock cannot move backwards once a take has activity; reset instead"
                    )
                self._moved = True
                if target < self._now:
                    self._now = target
                    return
                await self._step_to(target)
            finally:
                self._pending = None

    async def advance_seconds(self, seconds: float) -> None:
        """Move forward by ``seconds`` (rejecting negatives), stepping through due waiters."""
        if seconds < 0:
            raise ValueError("advance_seconds must not be negative")
        if seconds == 0:
            return
        async with self._lock:
            target = self._now + timedelta(seconds=seconds)
            self._pending = target
            try:
                await self._settle(None, hold=self._lead_in)  # the current instant's work first
                self._moved = True
                await self._step_to(target)
            finally:
                self._pending = None

    async def drain(self, timeout: float | None = None) -> None:
        """Wait until every admitted message is recorded and its work is done or parked.

        The caller states that everything it has sent has been acknowledged (admitted), so no
        quiet window is needed to guess whether more is on its way; the wait is for work, not
        for silence. Raises :class:`SettleTimeoutError` after ``timeout`` wall seconds (default:
        the settle bound), unlike a move's settle, which logs and continues.
        """
        bound = timeout or self._settle_timeout
        try:
            # The bound covers waiting behind a clock move for the lock, not only the settle.
            async with asyncio.timeout(bound), self._lock:
                with self._drain_scope():
                    settled = await self._settle(None, timeout=bound)
        except TimeoutError:
            self._unsettled += 1
            settled = False
        if not settled:
            raise SettleTimeoutError(f"the take did not drain within {bound:g} s")

    async def _step_to(self, target: datetime) -> None:
        """Wake due waiters one at a time in ``(target, sequence)`` order, then land on target."""
        self._destination = target
        try:
            await self._wake_until(target)
        finally:
            self._destination = None

    async def _wake_until(self, target: datetime) -> None:
        while True:
            due = [waiter for waiter in self._waiters if waiter.target <= target]
            if not due:
                break
            waiter = min(due, key=lambda item: (item.target, item.sequence))
            self._waiters.remove(waiter)
            self._now = max(self._now, waiter.target)
            if not waiter.future.done():
                waiter.future.set_result(None)
            await self._settle(waiter.task)
        self._now = target

    async def _settle(
        self,
        woken: "asyncio.Task[Any] | None",
        *,
        hold: float = 0.0,
        timeout: float | None = None,
    ) -> bool:
        """Yield until the woken task and the take's work are done or parked (bounded).

        With ``hold``, the take must also stay quiet for that many wall seconds. Returns whether
        it settled; a timeout is counted in :attr:`unsettled` and logged.
        """
        loop = asyncio.get_running_loop()
        bound = self._settle_timeout if timeout is None else timeout
        deadline = loop.time() + bound
        quiet = 0
        since = loop.time()
        while quiet < 3 or loop.time() - since < hold:
            await asyncio.sleep(0)
            busy = (
                woken is not None and not woken.done() and not self.parked(woken)
            ) or self._busy(self.parked)
            if not busy:
                quiet += 1
                if hold and quiet >= 3:
                    await asyncio.sleep(0.002)
                continue
            quiet = 0
            since = loop.time()
            if loop.time() >= deadline:
                what = "step" if woken is not None else "lead-in before a move"
                self._unsettled += 1
                logger.warning(
                    "demo clock %s at %s did not settle within %.1f s; continuing",
                    what,
                    self._now,
                    bound,
                )
                return False
            await asyncio.sleep(0.001)
        return True
