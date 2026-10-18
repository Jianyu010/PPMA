"""``UrgentFirstLock``: one holder at a time; a waiting user goes before queued background work."""

import asyncio

import pytest

from ppma.core.facade.locks import UrgentFirstLock


async def _take(lock: UrgentFirstLock, name: str, order: list[str], *, urgent: bool) -> None:
    async with lock.hold(urgent=urgent):
        order.append(name)
        await asyncio.sleep(0)


@pytest.mark.anyio
async def test_an_urgent_waiter_goes_before_earlier_background_waiters() -> None:
    lock = UrgentFirstLock()
    order: list[str] = []
    async with lock.hold():
        waiters = [
            asyncio.create_task(_take(lock, "background 1", order, urgent=False)),
            asyncio.create_task(_take(lock, "background 2", order, urgent=False)),
        ]
        await asyncio.sleep(0)
        waiters.append(asyncio.create_task(_take(lock, "user", order, urgent=True)))
        await asyncio.sleep(0)
        assert order == []  # the holder is never interrupted
    await asyncio.gather(*waiters)
    assert order == ["user", "background 1", "background 2"]
    assert not lock.locked()


@pytest.mark.anyio
async def test_a_cancelled_waiter_neither_keeps_nor_blocks_the_lock() -> None:
    lock = UrgentFirstLock()
    order: list[str] = []
    async with lock.hold():
        cancelled = asyncio.create_task(_take(lock, "gone", order, urgent=True))
        await asyncio.sleep(0)
        later = asyncio.create_task(_take(lock, "next", order, urgent=False))
        await asyncio.sleep(0)
        cancelled.cancel()
        await asyncio.sleep(0)
    await later
    assert order == ["next"]
    assert not lock.locked()


@pytest.mark.anyio
async def test_a_waiter_cancelled_after_the_hand_over_passes_the_lock_on() -> None:
    lock = UrgentFirstLock()
    order: list[str] = []
    async with lock.hold():
        first = asyncio.create_task(_take(lock, "first", order, urgent=False))
        second = asyncio.create_task(_take(lock, "second", order, urgent=False))
        await asyncio.sleep(0)
    first.cancel()  # released to it, but it has not run yet
    await asyncio.gather(first, return_exceptions=True)
    await second
    assert order == ["second"]
    assert not lock.locked()


@pytest.mark.anyio
async def test_a_waiter_cancelled_right_before_a_release_leaves_quietly() -> None:
    """A server stopping cancels every waiter: a release may drop one before its task runs."""
    lock = UrgentFirstLock()
    order: list[str] = []
    async with lock.hold():
        gone = asyncio.create_task(_take(lock, "gone", order, urgent=False))
        await asyncio.sleep(0)
        gone.cancel()  # its future is cancelled now; the task runs its handler later
    results = await asyncio.gather(gone, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert order == []
    assert not lock.locked()
