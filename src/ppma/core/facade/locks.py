"""The space's ingest lock, which lets a waiting user go first (#688).

``asyncio.Lock`` wakes its waiters in arrival order, so a user's request or answer that reaches
a space while background intakes are queued on its lock waits for every one of them, each a
model call or more. ``UrgentFirstLock`` is the same mutual exclusion; on release it hands the
lock to the oldest urgent waiter, if any, else to the oldest other one. A running holder is
never interrupted, and urgent work cannot starve the rest for longer than urgent work keeps
arriving (a user's pace). A holder that works in resumable steps (an import's close, one commit
per chunk) calls ``let_urgent_in`` between steps: waiting urgent work runs, then the holder goes
on before any other waiter.
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ppma.common.profiling import NULL_PROFILER, Component, Profiler


class UrgentFirstLock:
    """A mutex whose release prefers urgent waiters; each group is served first come first."""

    def __init__(self, profiler: Profiler = NULL_PROFILER) -> None:
        self._profiler = profiler
        self._held = False
        self._urgent: deque[asyncio.Future[None]] = deque()
        self._other: deque[asyncio.Future[None]] = deque()

    def locked(self) -> bool:
        """Whether some holder has the lock."""
        return self._held

    @asynccontextmanager
    async def hold(self, *, urgent: bool = False) -> AsyncIterator[None]:
        """Hold the lock for the ``async with`` body; ``urgent`` waiters are woken first."""
        # Only the wait is timed: the body is the ingest itself, measured by its own spans.
        with self._profiler.span("core.lock_wait", component=Component.CORE):
            await self._acquire(urgent)
        try:
            yield
        finally:
            self._release()

    async def let_urgent_in(self) -> None:
        """For the holder, between two steps: let every waiting urgent holder run first, then
        take the lock back ahead of the other waiters. No urgent waiter: return at once."""
        if not self._urgent:
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._other.appendleft(waiter)
        self._release()
        try:
            await asyncio.shield(waiter)
        except asyncio.CancelledError:
            # The caller's ``hold`` releases on the way out: take the lock back first, so it
            # never releases a lock someone else holds.
            while not waiter.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(waiter)
            raise

    async def _acquire(self, urgent: bool) -> None:
        if not self._held and not self._urgent and not self._other:
            self._held = True
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        queue = self._urgent if urgent else self._other
        queue.append(waiter)
        await self._wait(waiter, queue)

    async def _wait(self, waiter: asyncio.Future[None], queue: deque[asyncio.Future[None]]) -> None:
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # Handed the lock just as we were cancelled: pass it on, never keep it.
                self._release()
            elif waiter in queue:  # a release may already have dropped it
                queue.remove(waiter)
            raise

    def _release(self) -> None:
        for queue in (self._urgent, self._other):
            while queue:
                waiter = queue.popleft()
                if not waiter.done():
                    waiter.set_result(None)  # the lock passes straight to it: still held
                    return
        self._held = False
