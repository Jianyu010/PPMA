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
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.views import Views
from ppma.runtime.demo_clock import DEFAULT_DEMO_START, DemoClock
from ppma.runtime.demo_tap import CursorPool, DemoTap
from ppma.runtime.service import Runtime


@dataclass(frozen=True, slots=True)
class Generation:
    """One demo take: epoch, clock, Runtime, Core, views and ledger tap."""

    epoch: int
    clock: DemoClock
    runtime: Runtime
    core: EpistemicCore
    views: Views
    tap: DemoTap


GenerationFactory = Callable[[int, DemoClock, DemoTap], Generation]
"""Builds a fresh generation from an epoch, a fresh clock and a fresh tap."""


class DemoController:
    """Owns the current demo generation; ``reset`` rebuilds and swaps it safely.

    The first generation is built eagerly (so the API can mount it) but not started until the
    application lifespan calls :meth:`start`.
    """

    def __init__(self, factory: GenerationFactory, *, start: datetime = DEFAULT_DEMO_START) -> None:
        self._factory = factory
        self._start = start
        self._cursors = CursorPool()
        self._lock = asyncio.Lock()
        self._generation = self._build(0)
        self._started = False

    @property
    def current(self) -> Generation:
        """The live generation."""
        return self._generation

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

        The cursor pool reserves each known space's head first, so the new take reports a strictly
        greater ``head`` and a tailer at the previous head never replays the old records.
        """
        async with self._lock:
            old = self._generation
            self._cursors.reserve_reset()
            generation = self._build(old.epoch + 1)
            await generation.runtime.start()
            self._generation = generation
            if self._started:
                await old.runtime.stop()
            self._started = True
            return generation

    def _build(self, epoch: int) -> Generation:
        clock = DemoClock(start=self._start)
        tap = DemoTap(self._cursors)
        return self._factory(epoch, clock, tap)
