"""One physical local call; waiting conversation precedes waiting background work."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ppma.hyper_agent.ports.tasks import Task


class LocalInferenceSlot:
    """No preemption or fresh deadline: only the next free position is prioritized."""

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._busy = False
        self._sequence = 0
        self._waiting: list[tuple[int, int]] = []

    @asynccontextmanager
    async def use(self, task: str) -> AsyncIterator[None]:
        priority = 0 if task.partition("@")[0] == Task.CONVERSE_REPLY else 1
        async with self._condition:
            self._sequence += 1
            ticket = (priority, self._sequence)
            self._waiting.append(ticket)
            try:
                await self._condition.wait_for(
                    lambda: not self._busy and ticket == min(self._waiting)
                )
                self._busy = True
            finally:
                self._waiting.remove(ticket)
                self._condition.notify_all()
        try:
            yield
        finally:
            async with self._condition:
                self._busy = False
                self._condition.notify_all()
