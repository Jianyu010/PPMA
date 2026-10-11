"""Unit tests for ``ppma.runtime.demo_clock`` — virtual time, waiters and the time policy."""

import asyncio
from datetime import UTC, datetime, timedelta

import anyio
import pytest

from ppma.runtime.demo_clock import DEFAULT_DEMO_START, ClockRewindError, DemoClock

_HISTORY = datetime(2026, 9, 1, tzinfo=UTC)


async def _settle() -> None:
    """Yield long enough for a created task to run up to its ``await``."""
    await anyio.sleep(0.01)


def test_default_start_is_the_deterministic_demo_instant() -> None:
    clock = DemoClock()
    assert clock.now() == DEFAULT_DEMO_START
    assert clock.now().tzinfo is UTC


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        DemoClock(start=datetime(2026, 10, 13, 6, 0, 0))
    clock = DemoClock()
    with pytest.raises(ValueError, match="timezone-aware"):
        clock.set(datetime(2026, 10, 13, 7, 0, 0))


@pytest.mark.anyio
async def test_sleep_zero_returns_immediately_and_registers_nothing() -> None:
    clock = DemoClock()
    await clock.sleep(0)
    assert clock._waiters == set()


@pytest.mark.anyio
async def test_sleep_wakes_when_the_target_is_reached() -> None:
    clock = DemoClock()
    woke: list[str] = []

    async def waiter() -> None:
        await clock.sleep(10)
        woke.append("a")

    task = asyncio.create_task(waiter())
    await _settle()
    clock.advance_seconds(9)
    await _settle()
    assert woke == []
    assert not task.done()
    clock.advance_seconds(1)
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
    clock.advance_seconds(10)
    await _settle()
    assert woke == ["ten"]
    clock.advance_seconds(10)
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
    assert clock._waiters == set()
    # Advancing past the cancelled target must not raise (no stale, already-done waiter).
    clock.advance_seconds(7200)


@pytest.mark.anyio
async def test_one_initial_rewind_then_backward_is_rejected() -> None:
    clock = DemoClock()
    clock.set(_HISTORY)
    assert clock.now() == _HISTORY
    # Forward from the rewound history is fine.
    clock.set(_HISTORY + timedelta(days=1))
    with pytest.raises(ClockRewindError):
        clock.set(_HISTORY)


@pytest.mark.anyio
async def test_backward_after_a_forward_move_is_rejected() -> None:
    clock = DemoClock()
    clock.advance_seconds(60)
    with pytest.raises(ClockRewindError):
        clock.set(DEFAULT_DEMO_START)


@pytest.mark.anyio
async def test_backward_with_a_pending_waiter_is_rejected() -> None:
    clock = DemoClock()
    task = asyncio.create_task(clock.sleep(60))
    await _settle()
    with pytest.raises(ClockRewindError):
        clock.set(DEFAULT_DEMO_START - timedelta(days=1))
    clock.advance_seconds(60)
    await task


def test_negative_advance_is_rejected() -> None:
    clock = DemoClock()
    with pytest.raises(ValueError, match="negative"):
        clock.advance_seconds(-1)


def test_set_to_the_same_instant_is_a_noop() -> None:
    clock = DemoClock()
    clock.set(DEFAULT_DEMO_START)
    assert clock.now() == DEFAULT_DEMO_START
