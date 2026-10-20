"""The space's ingest lock, which lets a waiting user go first (#688).

``asyncio.Lock`` wakes its waiters in arrival order, so a user's request or answer that reaches
a space while background intakes are queued on its lock waits for every one of them, each a
model call or more. ``UrgentFirstLock`` is the same mutual exclusion; on release it hands the
lock to the oldest urgent waiter, if any, else to the oldest other one. A running holder is
never interrupted, and urgent work cannot starve the rest for longer than urgent work keeps
arriving (a user's pace). A holder that works in resumable steps (an import's close, one commit
per chunk) calls ``let_urgent_in`` between steps: waiting urgent work runs, then the holder goes
on before any other waiter.

The Commander's wake reads whether urgent work is in or waiting (``urgent_done``): a wake waits
for a user's intake already in flight, so its one decide sees that change too (#926).
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class UrgentFirstLock:
    """A mutex whose release prefers urgent waiters; each group is served first come first."""

    def __init__(self) -> None:
        self._held = False
        self._held_urgent = False
        self._urgent: deque[asyncio.Future[None]] = deque()
        self._other: deque[asyncio.Future[None]] = deque()
        self._idle: list[asyncio.Future[None]] = []

    def locked(self) -> bool:
        """Whether some holder has the lock."""
        return self._held

    def urgent_busy(self) -> bool:
        """Whether an urgent holder has the lock or an urgent waiter is queued for it."""
        return self._held_urgent or any(not waiter.done() for waiter in self._urgent)

    async def urgent_done(self) -> None:
        """Return once no urgent holder has the lock and none waits for it; at once if none.

        Urgent work that queues before then is waited for too, so a caller bounds the wait.
        """
        if not self.urgent_busy():
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._idle.append(waiter)
        try:
            await waiter
        finally:
            if waiter in self._idle:
                self._idle.remove(waiter)

    @asynccontextmanager
    async def hold(self, *, urgent: bool = False) -> AsyncIterator[None]:
        """Hold the lock for the ``async with`` body; ``urgent`` waiters are woken first."""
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
        urgent = self._held_urgent
        self._release()
        try:
            await asyncio.shield(waiter)
            self._held_urgent = urgent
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
            self._held_urgent = urgent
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
                self._notify_idle()
            raise

    def _release(self) -> None:
        self._handoff()
        self._notify_idle()

    def _notify_idle(self) -> None:
        if self.urgent_busy():
            return
        for waiter in self._idle:
            if not waiter.done():
                waiter.set_result(None)
        self._idle.clear()

    def _handoff(self) -> None:
        for queue, urgent in ((self._urgent, True), (self._other, False)):
            while queue:
                waiter = queue.popleft()
                if not waiter.done():
                    waiter.set_result(None)  # the lock passes straight to it: still held
                    self._held_urgent = urgent
                    return
        self._held = False
        self._held_urgent = False
