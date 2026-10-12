"""Schedule only committed timer intents; reconstruct pending work from state on restart.

Timers are stored under ``scheduler/timers/<id>`` by epistemic.commit. Runtime never writes
those records. A fired trigger carries the record version, so intake can reject stale work.
The Core completes or reschedules the record in the same transaction as its resulting state.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ppma.epistemic.triggers import TimerTrigger
from ppma.persistence.read import StateReader, StateRecord
from ppma.runtime.activation import Sleeper

logger = logging.getLogger(__name__)
TIMER_PREFIX = "scheduler/timers/"


class ScheduledTimer(BaseModel):
    """Validated read of a committed timer intent, independent of inference."""

    model_config = ConfigDict(extra="allow")
    timer_id: str
    due_at: datetime
    status: str = "pending"
    payload: dict[str, Any]

    @field_validator("due_at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timer deadlines must be timezone-aware")
        return value


@dataclass(slots=True)
class _Armed:
    version: int
    task: asyncio.Task[None]


class Scheduler:
    """One sleeper per pending committed timer, with cancellation and recovery."""

    def __init__(
        self,
        state: StateReader,
        *,
        clock: Callable[[], datetime],
        sleep: Sleeper,
        submit: Callable[[TimerTrigger], None],
    ) -> None:
        self._state = state
        self._clock = clock
        self._sleep = sleep
        self._submit = submit
        self._armed: dict[tuple[str, str], _Armed] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._stopped = False

    async def refresh(self, space: str) -> None:
        """Reconcile sleepers against committed state, including overdue recovered intents."""
        async with self._locks.setdefault(space, asyncio.Lock()):
            if self._stopped:
                return
            records = await self._state.list(space, prefix=TIMER_PREFIX)
            pending: dict[str, StateRecord] = {}
            for record in records:
                timer = ScheduledTimer.model_validate(record.value)
                if timer.status == "pending":
                    pending[record.key] = record
            for identity, armed in list(self._armed.items()):
                if identity[0] != space:
                    continue
                latest = pending.get(identity[1])
                if latest is None or latest.version != armed.version:
                    armed.task.cancel()
                    await asyncio.gather(armed.task, return_exceptions=True)
                    del self._armed[identity]
            for key, record in pending.items():
                identity = (space, key)
                if identity not in self._armed:
                    task = asyncio.create_task(self._fire(record), name=f"timer:{space}:{key}")
                    task.add_done_callback(self._retrieve)
                    self._armed[identity] = _Armed(record.version, task)

    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        """Every armed sleeper task (some may be done until the next refresh)."""
        return tuple(armed.task for armed in self._armed.values())

    @staticmethod
    def _retrieve(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Scheduled timer failed", exc_info=error)

    async def _fire(self, record: StateRecord) -> None:
        timer = ScheduledTimer.model_validate(record.value)
        delay = (timer.due_at - self._clock()).total_seconds()
        fired_at = self._clock()
        if delay > 0:
            await self._sleep(delay)
            fired_at = timer.due_at  # its logical due time; an overdue recovery fires "now"
        current = await self._state.get(record.space, record.key)
        if self._stopped or current is None or current.version != record.version:
            return
        payload = {**timer.payload, "timer_key": record.key, "timer_version": record.version}
        self._submit(TimerTrigger(record.space, timer.timer_id, fired_at, payload))

    async def stop(self) -> None:
        """Cancel and await every sleeper; persisted intents remain available for recovery."""
        self._stopped = True
        tasks = [armed.task for armed in self._armed.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._armed.clear()
