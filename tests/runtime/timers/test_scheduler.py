"""Committed-timer scheduling and restart recovery without wall-time waits."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core.triggers import TimerTrigger
from ppma.runtime.demo.clock import DemoClock
from ppma.runtime.timers.scheduler import Scheduler
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)


async def save(
    state: InMemoryStateStore | SqliteStateStore, due: datetime, *, status: str = "pending"
) -> None:
    await state.commit(
        "demo",
        (
            StateChange(
                key="scheduler/timers/t1",
                value={
                    "timer_id": "t1",
                    "due_at": due.isoformat(),
                    "status": status,
                    "payload": {"kind": "hub_action", "hub_id": "h1"},
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )


async def settle() -> None:
    for _ in range(12):
        await asyncio.sleep(0)


@pytest.mark.anyio
async def test_schedules_committed_timer_once_at_virtual_deadline() -> None:
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[TimerTrigger] = []
    await save(state, NOW + timedelta(hours=1))
    scheduler = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await scheduler.refresh("demo")
    await settle()
    await clock.advance_seconds(3599)
    await settle()
    assert fired == []
    await clock.advance_seconds(1)
    await settle()
    assert len(fired) == 1
    assert isinstance(fired[0], TimerTrigger)
    assert fired[0].payload["kind"] == "hub_action"
    assert fired[0].payload["timer_version"] == 1
    await scheduler.refresh("demo")
    await settle()
    assert len(fired) == 1
    await scheduler.stop()


@pytest.mark.anyio
async def test_a_fired_timer_still_pending_is_re_armed_until_it_completes() -> None:
    # A fire whose handler fails leaves the timer pending (the Core never completed it), so the
    # next refresh must re-arm it rather than leave it stuck (PPMA#109).
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[TimerTrigger] = []
    await save(state, NOW + timedelta(hours=1))
    scheduler = Scheduler(
        state, clock=clock.now, sleep=clock.sleep, submit=fired.append, rearm_grace=0.0
    )
    await scheduler.refresh("demo")
    await settle()
    await clock.advance_seconds(3600)
    await settle()
    assert len(fired) == 1
    await scheduler.refresh("demo")
    await settle()
    assert len(fired) == 2
    # Once the Core completes it, refresh drops it and it never fires again.
    await save(state, NOW + timedelta(hours=1), status="completed")
    await scheduler.refresh("demo")
    await settle()
    assert len(fired) == 2
    await scheduler.stop()


@pytest.mark.anyio
async def test_updated_timer_cancels_stale_deadline_and_recovers_after_restart() -> None:
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[TimerTrigger] = []
    await save(state, NOW + timedelta(hours=1))
    scheduler = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await scheduler.refresh("demo")
    await settle()
    await save(state, NOW + timedelta(hours=2))
    await scheduler.refresh("demo")
    await clock.advance_seconds(3600)
    await settle()
    assert fired == []
    await scheduler.stop()
    restarted = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await restarted.refresh("demo")
    await clock.advance_seconds(3600)
    await settle()
    assert len(fired) == 1
    assert fired[0].payload["timer_version"] == 2
    await restarted.stop()


@pytest.mark.anyio
async def test_completed_timer_and_other_space_never_fire() -> None:
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[TimerTrigger] = []
    await save(state, NOW, status="completed")
    scheduler = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await scheduler.refresh("elsewhere")
    await scheduler.refresh("demo")
    await settle()
    assert fired == []
    await scheduler.stop()


@pytest.mark.anyio
async def test_overdue_timer_recovers_from_reopened_sqlite(tmp_path: Path) -> None:
    from ppma.storage.adapters.sqlite import SqliteStateStore

    path = tmp_path / "recovery.sqlite"
    state = SqliteStateStore(path)
    await save(state, NOW + timedelta(hours=1))
    await state.close()
    reopened = SqliteStateStore(path)
    clock = DemoClock(start=NOW + timedelta(hours=2))
    fired: list[TimerTrigger] = []
    scheduler = Scheduler(reopened, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    try:
        await scheduler.refresh("demo")
        for _ in range(100):
            if fired:
                break
            await asyncio.sleep(0.001)
        assert len(fired) == 1
        assert fired[0].fired_at == clock.now()
        assert fired[0].payload["timer_version"] == 1
    finally:
        await scheduler.stop()
        await reopened.close()


@pytest.mark.anyio
async def test_a_day_jump_fires_hourly_timers_in_order_with_their_own_due_times() -> None:
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[tuple[TimerTrigger, datetime]] = []
    order = [7, 2, 11, 0, 5, 9, 1, 10, 3, 8, 4, 6]  # committed out of deadline order
    await state.commit(
        "demo",
        tuple(
            StateChange(
                key=f"scheduler/timers/t{index:02d}",
                value={
                    "timer_id": f"t{index:02d}",
                    "due_at": (NOW + timedelta(hours=index + 1)).isoformat(),
                    "status": "pending",
                    "payload": {"kind": "hub_action", "hub_id": "h1"},
                },
            )
            for index in order
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    scheduler = Scheduler(
        state,
        clock=clock.now,
        sleep=clock.sleep,
        submit=lambda trigger: fired.append((trigger, clock.now())),
    )
    await scheduler.refresh("demo")
    await settle()
    await clock.advance_seconds(24 * 3600)
    await settle()
    assert [trigger.timer_id for trigger, _ in fired] == [f"t{index:02d}" for index in range(12)]
    for index, (trigger, submitted_at) in enumerate(fired):
        assert trigger.fired_at == NOW + timedelta(hours=index + 1)
        assert submitted_at == trigger.fired_at
    await scheduler.stop()
