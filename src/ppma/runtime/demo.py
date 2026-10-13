"""Demo composition and lifecycle: generations that a reset can swap atomically (PPMA#54).

A :class:`Generation` is one complete take: its clock, Runtime, Core, views and ledger tap over
fresh stores. :class:`DemoController` owns the current generation and rebuilds the whole object
graph on reset (bootstrap supplies the factory, so adapters are wired in one place, invariant 6).

Isolation: generations hold disjoint objects, so in-flight work on a replaced generation can only
write to the take being discarded. The controller serializes start/stop/reset behind an
``asyncio.Lock`` and swaps ``current`` in one synchronous step before awaiting the old runtime's
stop, so no old task can touch the new take and the lifespan never closes over a stale runtime.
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
    ) -> None:
        self._factory = factory
        self._start = start
        self._settle_timeout = settle_timeout
        self._lock = asyncio.Lock()
        self._generation = self._build()
        self._started = False

    @property
    def current(self) -> Generation:
        """The live generation."""
        return self._generation

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[Generation]:
        """Bind a finite request to a take while excluding reset."""
        async with self._lock:
            yield self._generation

    async def start(self) -> None:
        """Start the current generation (idempotent)."""
        async with self._lock:
            if self._started:
                return
            await self._generation.runtime.start()
            self._started = True

    async def stop(self) -> None:
        """Stop the current generation (idempotent)."""
        async with self._lock:
            if not self._started:
                return
            self._started = False
            await self._generation.runtime.stop()

    async def reset(self) -> Generation:
        """Build a fresh generation, swap it in, then stop the old one; returns the new take.

        Each take owns its cursor pool. A fresh string epoch identifies resets even when
        the new history already exceeds the old head between polls.
        """
        async with self._lock:
            old = self._generation
            generation = self._build()
            await generation.runtime.start()
            self._generation = generation
            if self._started:
                await old.runtime.stop()
            self._started = True
            return generation

    def _build(self) -> Generation:
        clock = DemoClock(start=self._start, settle_timeout=self._settle_timeout)
        tap = DemoTap(CursorPool())
        return self._factory(str(uuid4()), clock, tap)
