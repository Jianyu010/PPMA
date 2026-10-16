"""A stale hub action timer is a NOOP and must not start an action pass."""

from pathlib import Path

import pytest

from ppma.bootstrap import _wire
from ppma.core.triggers import BACKGROUND, TimerTrigger
from ppma.runtime.demo.clock import DemoClock


@pytest.mark.anyio
async def test_stale_hub_action_timer_queues_no_action(tmp_path: Path) -> None:
    clock = DemoClock()
    runtime, _, _ = _wire(tmp_path, core="legacy", clock=clock.now, sleep=clock.sleep, demo=True)
    try:
        trigger = TimerTrigger(
            "demo",
            "gone",
            clock.now(),
            {"kind": "hub_action", "timer_key": "scheduler/timers/gone", "timer_version": 1},
        )
        handled = await runtime._handle(trigger, BACKGROUND, None)
        assert handled.decision.rationale == "Stale scheduled timer"
        assert not runtime._lanes[BACKGROUND.name].busy
    finally:
        await runtime.stop()
