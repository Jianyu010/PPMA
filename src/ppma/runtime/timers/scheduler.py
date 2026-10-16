"""Schedule only committed timer intents; reconstruct pending work from state on restart.

Timers are stored under ``scheduler/timers/<id>`` by epistemic.commit. Runtime never writes
those records. A fired trigger carries the record version, so intake can reject stale work.
The Core completes or reschedules the record in the same transaction as its resulting state.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ppma.core.triggers import TimerTrigger
from ppma.runtime.timers.activation import Sleeper
from ppma.storage.ports.read import StateReader, StateRecord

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


MAX_TRANSIENT_REFIRES = 3
"""How often one timer version is re-armed after a transient failure before the failure counts as
permanent. The re-arm grace runs on the domain clock, so a single demo clock move can wake a
re-armed timer again; this cap keeps a persistent outage (e.g. a long 429) from re-firing it
without bound (PPMA#140 review)."""


class Scheduler:
    """One sleeper per pending committed timer, with cancellation and recovery.

    ``rearm_grace`` is how long a timer that already fired once is held before it fires again:
    when a fire's handler fails, the Core leaves the timer ``pending``, so the next ``refresh``
    re-arms it rather than leaving it stuck. A permanent failure instead marks the timer
    ``failed`` through the Core, so ``refresh`` drops it.
    """

    def __init__(
        self,
        state: StateReader,
        *,
        clock: Callable[[], datetime],
        sleep: Sleeper,
        submit: Callable[[TimerTrigger], None],
        rearm_grace: float = 60.0,
    ) -> None:
        self._state = state
        self._clock = clock
        self._sleep = sleep
        self._submit = submit
        self._rearm_grace = rearm_grace
        self._armed: dict[tuple[str, str], _Armed] = {}
        self._cooldown: dict[tuple[str, str], datetime] = {}
        self._transient: dict[tuple[str, str, int], int] = {}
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
                if latest is None or latest.version != armed.version or armed.task.done():
                    # A done task whose timer is still pending fired but was not completed by the
                    # Core: its handler failed. Drop the handle so the timer is re-armed below,
                    # after a grace, instead of staying stuck `pending` forever (PPMA#109).
                    if not armed.task.done():
                        armed.task.cancel()
                        await asyncio.gather(armed.task, return_exceptions=True)
                    del self._armed[identity]
                    if latest is not None and latest.version == armed.version:
                        self._cooldown[identity] = self._clock() + timedelta(
                            seconds=self._rearm_grace
                        )
            for key, record in pending.items():
                identity = (space, key)
                if identity not in self._armed:
                    not_before = self._cooldown.pop(identity, None)
                    task = asyncio.create_task(
                        self._fire(record, not_before), name=f"timer:{space}:{key}"
                    )
                    task.add_done_callback(self._retrieve)
                    self._armed[identity] = _Armed(record.version, task)
            for identity in list(self._cooldown):
                if identity[0] == space and pending.get(identity[1]) is None:
                    self._cooldown.pop(identity, None)

    def note_transient_failure(self, space: str, key: str, version: int) -> int:
        """Count one transient failure of timer ``key`` at ``version``; return the count so far."""
        identity = (space, key, version)
        self._transient[identity] = self._transient.get(identity, 0) + 1
        return self._transient[identity]

    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        """Every armed sleeper task (some may be done until the next refresh)."""
        return tuple(armed.task for armed in self._armed.values())

    @staticmethod
    def _retrieve(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Scheduled timer failed", exc_info=error)

    async def _fire(self, record: StateRecord, not_before: datetime | None = None) -> None:
        timer = ScheduledTimer.model_validate(record.value)
        delay = (timer.due_at - self._clock()).total_seconds()
        fired_at = self._clock()
        if delay > 0:
            await self._sleep(delay)
            fired_at = timer.due_at  # its logical due time; an overdue recovery fires "now"
        if not_before is not None and not_before > self._clock():
            # A re-armed timer that already fired: wait out the grace so a persistent failure
            # cannot hot-loop, and log the re-fire at the wall time it actually happened.
            await self._sleep((not_before - self._clock()).total_seconds())
            fired_at = self._clock()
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
