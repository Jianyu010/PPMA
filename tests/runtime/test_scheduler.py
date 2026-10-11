"""Committed-timer scheduling and restart recovery without wall-time waits."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.adapters.storage.sqlite import SqliteStateStore
from ppma.epistemic.triggers import TimerTrigger
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma.runtime.demo_clock import DemoClock
from ppma.runtime.scheduler import Scheduler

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
    clock.advance_seconds(3599)
    await settle()
    assert fired == []
    clock.advance_seconds(1)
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
async def test_updated_timer_cancels_stale_deadline_and_recovers_after_restart() -> None:
    clock, state = DemoClock(start=NOW), InMemoryStateStore()
    fired: list[TimerTrigger] = []
    await save(state, NOW + timedelta(hours=1))
    scheduler = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await scheduler.refresh("demo")
    await settle()
    await save(state, NOW + timedelta(hours=2))
    await scheduler.refresh("demo")
    clock.advance_seconds(3600)
    await settle()
    assert fired == []
    await scheduler.stop()
    restarted = Scheduler(state, clock=clock.now, sleep=clock.sleep, submit=fired.append)
    await restarted.refresh("demo")
    clock.advance_seconds(3600)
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
    from ppma.adapters.storage.sqlite import SqliteStateStore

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
