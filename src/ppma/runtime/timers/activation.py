"""The Runtime's sleep seam: ``Sleeper``, the wall-clock ``default_sleep`` and ``ParkingSleep``.

Every timer is committed state (``runtime.timers.scheduler``); this module only names how a
component waits, so tests can swap in a fast one. ``ParkingSleep`` is the wall-clock sleeper the
server wires: it also knows which tasks are asleep on it, so the settle barrier can tell a timer
waiting for tomorrow (parked) from work in progress.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

Sleeper = Callable[[float], Awaitable[None]]
"""Wait ``seconds`` and then return (``asyncio.sleep`` by default)."""


async def default_sleep(seconds: float) -> None:
    """Default sleeper: ``asyncio.sleep``."""
    await asyncio.sleep(seconds)


class ParkingSleep:
    """A wall-clock sleeper that records which tasks are waiting on it."""

    def __init__(self, sleep: Sleeper = default_sleep) -> None:
        self._sleep = sleep
        self._asleep: dict[asyncio.Task[Any], int] = {}

    async def __call__(self, seconds: float) -> None:
        task = asyncio.current_task()
        if task is None or seconds <= 0:
            await self._sleep(seconds)
            return
        self._asleep[task] = self._asleep.get(task, 0) + 1
        try:
            await self._sleep(seconds)
        finally:
            left = self._asleep[task] - 1
            if left:
                self._asleep[task] = left
            else:
                del self._asleep[task]

    def parked(self, task: "asyncio.Task[Any]") -> bool:
        """Whether ``task`` is asleep here (idle until its deadline)."""
        return task in self._asleep
