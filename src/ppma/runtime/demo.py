"""Demo composition and lifecycle: generations that a reset can swap atomically (PPMA#54).

A :class:`Generation` is one complete take: its clock, Runtime, Core, views and ledger tap over
fresh stores. :class:`DemoController` owns the current generation and rebuilds the whole object
graph on reset (bootstrap supplies the factory, so adapters are wired in one place, invariant 6).

Isolation: generations hold disjoint objects, so in-flight work on a replaced generation can only
write to the take being discarded. Finite requests hold a **shared** lease, so any number of them
run concurrently; ``start``/``stop``/``reset`` hold it **exclusively**, waiting for the shared
leases in flight and blocking new ones while they wait or run (writer preference, so a reset is
never starved by polling). A reset swaps ``current`` in one synchronous step before awaiting the
old runtime's stop, so no old task can touch the new take and the lifespan never closes over a
stale runtime.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.views import Views
from ppma.runtime.demo_activity import DemoActivity
from ppma.runtime.demo_clock import DEFAULT_DEMO_START, SETTLE_TIMEOUT_S, DemoClock
from ppma.runtime.demo_tap import CursorPool, DemoTap
from ppma.runtime.service import Runtime


@dataclass(frozen=True, slots=True)
class Generation:
    """One demo take: epoch, clock, Runtime, Core, views, ledger tap and activity board."""

    epoch: str
    clock: DemoClock
    runtime: Runtime
    core: EpistemicCore
    views: Views
    tap: DemoTap
    activity: DemoActivity


GenerationFactory = Callable[[str, DemoClock, DemoTap], Generation]
"""Builds a fresh generation from an epoch, a fresh clock and a fresh tap."""


class _LeaseLock:
    """A readers/writer lock for the demo controller's generation lease.

    ``shared`` takes a readers' lease: many may be held at once. ``exclusive`` waits for every
    shared lease in flight to be released and, while it waits or runs, new shared leases wait
    (writer preference), so a reset or a lifecycle call is never starved by polling.
    """

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._shared = 0
        self._exclusive_waiting = 0
        self._exclusive = False

    @asynccontextmanager
    async def shared(self) -> AsyncIterator[None]:
        """Hold the shared lease; many may hold it, all excluding an exclusive holder."""
        async with self._condition:
            while self._exclusive or self._exclusive_waiting:
                await self._condition.wait()
            self._shared += 1
        try:
            yield
        finally:
            async with self._condition:
                self._shared -= 1
                if self._shared == 0:
                    self._condition.notify_all()

    @asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """Hold the exclusive lease; waits for shared leases and blocks new ones while held."""
        async with self._condition:
            self._exclusive_waiting += 1
            try:
                while self._exclusive or self._shared:
                    await self._condition.wait()
            except BaseException:
                # A cancelled waiter must wake the shared leases it was holding back.
                self._exclusive_waiting -= 1
                self._condition.notify_all()
                raise
            self._exclusive_waiting -= 1
            self._exclusive = True
        try:
            yield
        finally:
            async with self._condition:
                self._exclusive = False
                self._condition.notify_all()


class DemoController:
    """Owns the current demo generation; ``reset`` rebuilds and swaps it safely.

    The first generation is built eagerly (so the API can mount it) but not started until the
    application lifespan calls :meth:`start`.
    """

    def __init__(
        self,
        factory: GenerationFactory,
        *,
        start: datetime = DEFAULT_DEMO_START,
        settle_timeout: float = SETTLE_TIMEOUT_S,
        resume_start: datetime | None = None,
        write_clock: Callable[[datetime], None] | None = None,
    ) -> None:
        self._factory = factory
        # A resumed take starts its first generation at the saved clock instant; every later
        # generation (a reset) starts at the deterministic default (PPMA#227).
        self._default_start = start
        self._start = start if resume_start is None else resume_start
        self._settle_timeout = settle_timeout
        self._write_clock = write_clock
        self._lease = _LeaseLock()
        self._generation = self._build()
        if resume_start is not None:
            # A resumed take's clock already sits at the saved instant; seal it so the first
            # absolute /_demo/clock request cannot rewind the restored take (PPMA#227).
            self._generation.clock.seal()
        self._start = self._default_start
        self._started = False

    @property
    def current(self) -> Generation:
        """The live generation."""
        return self._generation

    async def persist_clock(self) -> None:
        """Write the live take's clock to its take dir; a no-op without a take dir.

        The write is blocking file I/O, so it runs in a worker thread and never stalls the event
        loop (AGENTS.md §7).
        """
        if self._write_clock is not None:
            await asyncio.to_thread(self._write_clock, self._generation.clock.now())

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[Generation]:
        """Bind a finite request to a take under a shared lease.

        Any number of finite requests may hold it at once; ``start``/``stop``/``reset`` take it
        exclusively, so they wait for every lease in flight and block new ones while they run.
        """
        async with self._lease.shared():
            yield self._generation

    async def start(self) -> None:
        """Start the current generation (idempotent)."""
        async with self._lease.exclusive():
            if self._started:
                return
            await self._generation.runtime.start()
            self._started = True
            await self.persist_clock()

    async def stop(self) -> None:
        """Stop the current generation (idempotent)."""
        async with self._lease.exclusive():
            if not self._started:
                return
            self._started = False
            await self._generation.runtime.stop()

    async def reset(self) -> Generation:
        """Stop the old take, build and start a fresh one, then swap it in; returns the new take.

        Each take owns its cursor pool. A fresh string epoch identifies resets even when
        the new history already exceeds the old head between polls. The old runtime is stopped
        before the new one is built so a fixed take dir can be cleared with no open store; the
        exclusive lease means no request can observe the intermediate state (PPMA#227).
        """
        async with self._lease.exclusive():
            old = self._generation
            if self._started:
                await old.runtime.stop()
            generation = self._build()
            await generation.runtime.start()
            self._generation = generation
            self._started = True
            await self.persist_clock()
            return generation

    def _build(self) -> Generation:
        clock = DemoClock(start=self._start, settle_timeout=self._settle_timeout)
        tap = DemoTap(CursorPool())
        return self._factory(str(uuid4()), clock, tap)
