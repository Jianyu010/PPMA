"""Activation: PPMA's own command-expiry timers (ADR-0011; docs/architecture.md §2, 01).

After a handled decision issues commands, the Runtime schedules one command-expiry timer per
command. Each timer sleeps until the command's ``expires_at + grace`` and then submits a
command-expiry ``TimerTrigger`` to the background lane, so a command whose outcome never arrives
is surfaced as ``no_outcome`` — a delivery/app problem, never a user signal (docs/contract.md §6).
v0 timers are in-memory and lost on restart (ADR-0011).
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from ppma.epistemic.triggers import TimerTrigger

Sleeper = Callable[[float], Awaitable[None]]
"""Wait ``seconds`` and then return (``asyncio.sleep`` by default)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def default_sleep(seconds: float) -> None:
    """Default sleeper: ``asyncio.sleep``."""
    await asyncio.sleep(seconds)


def expiry_delay(expires_at: datetime, grace: timedelta, now: datetime) -> float:
    """Seconds until ``expires_at + grace`` from ``now`` (0 or less means already due)."""
    return (expires_at + grace - now).total_seconds()


class ExpiryTimers:
    """Fires one command-expiry ``TimerTrigger`` per issued command (ADR-0011).

    ``grace`` is added to each command's deadline before the timer fires; ``clock`` and ``sleep``
    are injectable so tests can shrink both to real time without waiting. ``submit`` hands the
    fired trigger to the Runtime, which queues it on the background lane.
    """

    def __init__(
        self,
        *,
        grace: timedelta = timedelta(seconds=60),
        clock: Callable[[], datetime] = _utcnow,
        sleep: Sleeper = default_sleep,
        submit: Callable[[TimerTrigger], None],
    ) -> None:
        self._grace = grace
        self._clock = clock
        self._sleep = sleep
        self._submit = submit

    async def run(self, space: str, command_id: str, expires_at: datetime) -> None:
        """Wait until the command's deadline plus grace, then fire its expiry trigger."""
        delay = expiry_delay(expires_at, self._grace, self._clock())
        if delay > 0:
            await self._sleep(delay)
        self._submit(
            TimerTrigger(
                space=space,
                timer_id=f"expiry:{command_id}",
                fired_at=self._clock(),
                payload={"kind": "command_expiry", "command_id": command_id},
            )
        )
