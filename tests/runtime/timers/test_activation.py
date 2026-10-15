"""Tests for ``ppma.runtime.timers.activation`` — command-expiry timers (ADR-0011)."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.core.triggers import TimerTrigger
from ppma.runtime.timers.activation import ExpiryTimers

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


class _Recorder:
    """Captures the delays a timer slept for and the triggers it fired."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.fired: list[TimerTrigger] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def submit(self, trigger: TimerTrigger) -> None:
        self.fired.append(trigger)


@pytest.mark.anyio
async def test_timer_fires_command_expiry_trigger_with_grace() -> None:
    recorder = _Recorder()
    timers = ExpiryTimers(
        grace=timedelta(seconds=5),
        clock=lambda: _NOW,
        sleep=recorder.sleep,
        submit=recorder.submit,
    )

    await timers.run("s1", "cmd-1", _NOW + timedelta(seconds=10))

    assert recorder.sleeps == [15.0]
    assert len(recorder.fired) == 1
    trigger = recorder.fired[0]
    assert trigger.space == "s1"
    assert trigger.timer_id == "expiry:cmd-1"
    assert trigger.fired_at == _NOW
    assert dict(trigger.payload) == {"kind": "command_expiry", "command_id": "cmd-1"}


@pytest.mark.anyio
async def test_timer_fires_immediately_when_already_due() -> None:
    recorder = _Recorder()
    timers = ExpiryTimers(
        grace=timedelta(seconds=5),
        clock=lambda: _NOW,
        sleep=recorder.sleep,
        submit=recorder.submit,
    )

    await timers.run("s1", "cmd-2", _NOW - timedelta(seconds=10))

    assert recorder.sleeps == []
    assert len(recorder.fired) == 1
    assert recorder.fired[0].timer_id == "expiry:cmd-2"
