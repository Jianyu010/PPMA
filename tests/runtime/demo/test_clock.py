"""Unit tests for ``ppma.runtime.demo.clock`` — virtual time, waiters and the time policy."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import anyio
import pytest

from ppma.runtime.demo.clock import (
    DEFAULT_DEMO_START,
    ClockRewindError,
    DemoClock,
    SettleTimeoutError,
)

_HISTORY = datetime(2026, 9, 1, tzinfo=UTC)


async def _settle() -> None:
    """Yield long enough for a created task to run up to its ``await``."""
    await anyio.sleep(0.01)


def test_default_start_is_the_deterministic_demo_instant() -> None:
    clock = DemoClock()
    assert clock.now() == DEFAULT_DEMO_START
    assert clock.now().tzinfo is UTC


@pytest.mark.anyio
async def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        DemoClock(start=datetime(2026, 10, 13, 6, 0, 0))
    clock = DemoClock()
    with pytest.raises(ValueError, match="timezone-aware"):
        await clock.set(datetime(2026, 10, 13, 7, 0, 0))


@pytest.mark.anyio
async def test_sleep_zero_returns_immediately_and_registers_nothing() -> None:
    clock = DemoClock()
    await clock.sleep(0)
    assert clock._waiters == []


@pytest.mark.anyio
async def test_sleep_wakes_when_the_target_is_reached() -> None:
    clock = DemoClock()
    woke: list[str] = []

    async def waiter() -> None:
        await clock.sleep(10)
        woke.append("a")

    task = asyncio.create_task(waiter())
    await _settle()
    await clock.advance_seconds(9)
    await _settle()
    assert woke == []
    assert not task.done()
    await clock.advance_seconds(1)
    await task
    assert woke == ["a"]


@pytest.mark.anyio
async def test_multiple_waiters_wake_at_their_own_targets() -> None:
    clock = DemoClock()
    woke: list[str] = []

    async def waiter(tag: str, seconds: int) -> None:
        await clock.sleep(seconds)
        woke.append(tag)

    tasks = [
        asyncio.create_task(waiter("ten", 10)),
        asyncio.create_task(waiter("twenty-1", 20)),
        asyncio.create_task(waiter("twenty-2", 20)),
    ]
    await _settle()
    await clock.advance_seconds(10)
    await _settle()
    assert woke == ["ten"]
    await clock.advance_seconds(10)
    await asyncio.gather(*tasks)
    assert woke[0] == "ten"
    assert set(woke) == {"ten", "twenty-1", "twenty-2"}


@pytest.mark.anyio
async def test_cancellation_removes_the_waiter() -> None:
    clock = DemoClock()
    task = asyncio.create_task(clock.sleep(3600))
    await _settle()
    assert len(clock._waiters) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert clock._waiters == []
    # Advancing past the cancelled target must not raise (no stale, already-done waiter).
    await clock.advance_seconds(7200)


@pytest.mark.anyio
async def test_one_initial_rewind_then_backward_is_rejected() -> None:
    clock = DemoClock()
    await clock.set(_HISTORY)
    assert clock.now() == _HISTORY
    # Forward from the rewound history is fine.
    await clock.set(_HISTORY + timedelta(days=1))
    with pytest.raises(ClockRewindError):
        await clock.set(_HISTORY)


@pytest.mark.anyio
async def test_backward_after_a_forward_move_is_rejected() -> None:
    clock = DemoClock()
    await clock.advance_seconds(60)
    with pytest.raises(ClockRewindError):
        await clock.set(DEFAULT_DEMO_START)


@pytest.mark.anyio
async def test_backward_with_a_pending_waiter_is_rejected() -> None:
    clock = DemoClock()
    task = asyncio.create_task(clock.sleep(60))
    await _settle()
    with pytest.raises(ClockRewindError):
        await clock.set(DEFAULT_DEMO_START - timedelta(days=1))
    await clock.advance_seconds(60)
    await task


@pytest.mark.anyio
async def test_negative_advance_is_rejected() -> None:
    clock = DemoClock()
    with pytest.raises(ValueError, match="negative"):
        await clock.advance_seconds(-1)


@pytest.mark.anyio
async def test_set_to_the_same_instant_is_a_noop() -> None:
    clock = DemoClock()
    await clock.set(DEFAULT_DEMO_START)
    assert clock.now() == DEFAULT_DEMO_START


@pytest.mark.anyio
async def test_a_jump_wakes_waiters_in_deadline_order_at_their_own_instants() -> None:
    clock = DemoClock()
    woke: list[tuple[int, datetime]] = []

    async def waiter(hours: int) -> None:
        await clock.sleep(hours * 3600)
        woke.append((hours, clock.now()))

    # Created out of order: wake order must follow the deadlines, not creation or hashing.
    tasks = [asyncio.create_task(waiter(hours)) for hours in (5, 2, 9, 1, 7, 3)]
    await _settle()
    await clock.advance_seconds(24 * 3600)
    await asyncio.gather(*tasks)
    assert [hours for hours, _ in woke] == [1, 2, 3, 5, 7, 9]
    assert all(at == DEFAULT_DEMO_START + timedelta(hours=hours) for hours, at in woke)
    assert clock.now() == DEFAULT_DEMO_START + timedelta(hours=24)


@pytest.mark.anyio
async def test_work_scheduled_by_a_woken_waiter_fires_within_the_same_move() -> None:
    clock = DemoClock()
    seen: list[datetime] = []

    async def recurring() -> None:
        for _ in range(3):
            await clock.sleep(12 * 3600)
            seen.append(clock.now())

    task = asyncio.create_task(recurring())
    await _settle()
    await clock.advance_seconds(48 * 3600)
    await task
    assert seen == [DEFAULT_DEMO_START + timedelta(hours=12 * step) for step in (1, 2, 3)]


@pytest.mark.anyio
async def test_work_woken_inside_a_move_sees_the_moves_destination_as_its_horizon() -> None:
    clock = DemoClock()
    seen: list[tuple[datetime, datetime]] = []

    async def waiter() -> None:
        await clock.sleep(3600)
        seen.append((clock.now(), clock.horizon()))

    task = asyncio.create_task(waiter())
    await _settle()
    assert clock.horizon() == clock.now()
    await clock.advance_seconds(5 * 3600)
    await task
    start = DEFAULT_DEMO_START
    assert seen == [(start + timedelta(hours=1), start + timedelta(hours=5))]
    assert clock.horizon() == clock.now() == start + timedelta(hours=5)


@pytest.mark.anyio
async def test_a_move_first_lets_the_current_instants_work_finish() -> None:
    clock = DemoClock()
    pending = [True]
    clock.bind(lambda parked: pending[0], lead_in=0.02)
    moved = asyncio.create_task(clock.advance_seconds(3600))
    await anyio.sleep(0.05)
    assert clock.now() == DEFAULT_DEMO_START  # held while the take is busy
    pending[0] = False
    await moved
    assert clock.now() == DEFAULT_DEMO_START + timedelta(hours=1)


@pytest.mark.anyio
async def test_settle_timeout_bounds_a_busy_move_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = DemoClock(settle_timeout=0.1)
    loop = asyncio.get_running_loop()
    until = loop.time() + 0.3
    clock.bind(lambda parked: loop.time() < until)
    with caplog.at_level(logging.WARNING, logger="ppma.runtime.demo.clock"):
        start = loop.time()
        await clock.advance_seconds(3600)
        elapsed = loop.time() - start
    assert 0.08 <= elapsed < 0.35
    assert clock.now() == DEFAULT_DEMO_START + timedelta(hours=1)
    assert "did not settle within 0.1 s" in caplog.text


@pytest.mark.anyio
async def test_settle_timeout_waits_for_slower_work() -> None:
    clock = DemoClock(settle_timeout=5)
    loop = asyncio.get_running_loop()
    until = loop.time() + 0.3
    clock.bind(lambda parked: loop.time() < until)
    start = loop.time()
    await clock.advance_seconds(3600)
    elapsed = loop.time() - start
    assert elapsed >= 0.3
    assert elapsed < 1.5
    assert clock.now() == DEFAULT_DEMO_START + timedelta(hours=1)


@pytest.mark.anyio
async def test_drain_waits_for_work_and_raises_when_it_never_goes_idle() -> None:
    clock = DemoClock(settle_timeout=0.05)
    busy = [True]
    scopes: list[str] = []

    class _Scope:
        def __enter__(self) -> None:
            scopes.append("open")

        def __exit__(self, *exc: object) -> None:
            scopes.append("close")

    clock.bind(lambda parked: busy[0], drain_scope=_Scope)
    with pytest.raises(SettleTimeoutError, match="did not drain"):
        await clock.drain()
    assert clock.unsettled == 1
    assert scopes == ["open", "close"]
    busy[0] = False
    await clock.drain()
    assert clock.unsettled == 1


@pytest.mark.anyio
async def test_answer_horizon_is_the_requested_target_during_a_move_and_now_otherwise() -> None:
    clock = DemoClock()
    seen: list[datetime] = []

    def busy(parked: object) -> bool:
        seen.append(clock.answer_horizon())
        return False

    clock.bind(busy, lead_in=0.0)
    target = DEFAULT_DEMO_START + timedelta(days=2)
    assert clock.answer_horizon() == DEFAULT_DEMO_START
    await clock.set(target)
    assert seen  # the target is known before the lead-in wait
    assert all(horizon == target for horizon in seen)
    assert clock.answer_horizon() == target


@pytest.mark.anyio
async def test_a_drain_behind_a_long_move_times_out_on_its_own_bound() -> None:
    clock = DemoClock(settle_timeout=5.0)
    release = asyncio.Event()

    async def hold_the_lock() -> None:
        async with clock._lock:
            await release.wait()

    holder = asyncio.create_task(hold_the_lock())
    await _settle()
    with pytest.raises(SettleTimeoutError, match=r"did not drain within 0\.05"):
        await clock.drain(0.05)
    assert clock.unsettled == 1
    release.set()
    await holder
