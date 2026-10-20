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


@pytest.mark.anyio
async def test_a_long_holder_lets_urgent_waiters_in_and_keeps_its_place() -> None:
    """An import's close holds the lock over many chunks: between two it lets a waiting user
    in, then goes on before the background work queued behind it."""
    lock = UrgentFirstLock()
    order: list[str] = []
    async with lock.hold():
        background = asyncio.create_task(_take(lock, "background", order, urgent=False))
        user = asyncio.create_task(_take(lock, "user", order, urgent=True))
        await asyncio.sleep(0)
        order.append("chunk 1")
        await lock.let_urgent_in()
        order.append("chunk 2")
        await lock.let_urgent_in()  # nobody urgent waits: keeps the lock
        order.append("chunk 3")
    await asyncio.gather(background, user)
    assert order == ["chunk 1", "user", "chunk 2", "chunk 3", "background"]
    assert not lock.locked()


@pytest.mark.anyio
async def test_a_holder_cancelled_while_it_let_urgent_in_never_double_releases() -> None:
    lock = UrgentFirstLock()
    order: list[str] = []
    running = asyncio.Event()
    finish = asyncio.Event()

    async def user() -> None:
        async with lock.hold(urgent=True):
            running.set()
            await finish.wait()
            order.append("user")

    async def long_holder() -> None:
        async with lock.hold():
            asyncio.get_running_loop().call_soon(lambda: users.append(asyncio.create_task(user())))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await lock.let_urgent_in()
            order.append("holder again")

    users: list[asyncio.Task[None]] = []
    holder = asyncio.create_task(long_holder())
    await running.wait()
    holder.cancel()
    await asyncio.sleep(0)
    later = asyncio.create_task(_take(lock, "later", order, urgent=False))
    await asyncio.sleep(0)
    assert order == []  # the user still holds the lock alone
    finish.set()
    results = await asyncio.gather(holder, *users, later, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert order == ["user", "later"]
    assert not lock.locked()


@pytest.mark.anyio
async def test_urgent_done_waits_for_urgent_holders_and_waiters_only() -> None:
    """#926: a wake waits while urgent work holds or waits for the lock, never for the rest."""
    lock = UrgentFirstLock()
    await asyncio.wait_for(lock.urgent_done(), 1)  # free: at once
    async with lock.hold():
        assert not lock.urgent_busy()  # a background holder is not waited for
        order: list[str] = []
        user = asyncio.create_task(_take(lock, "user", order, urgent=True))
        await asyncio.sleep(0)
        assert lock.urgent_busy()  # an urgent waiter is
        done = asyncio.create_task(lock.urgent_done())
        background = asyncio.create_task(_take(lock, "background", order, urgent=False))
        await asyncio.sleep(0)
        assert not done.done()
    await done  # the user held the lock and let it go; the background waiter does not count
    assert order[0] == "user"
    await asyncio.gather(user, background)
    assert not lock.urgent_busy()


@pytest.mark.anyio
async def test_urgent_done_returns_when_the_only_urgent_waiter_is_cancelled() -> None:
    lock = UrgentFirstLock()
    async with lock.hold():
        user = asyncio.create_task(_take(lock, "user", [], urgent=True))
        await asyncio.sleep(0)
        done = asyncio.create_task(lock.urgent_done())
        await asyncio.sleep(0)
        user.cancel()
        await asyncio.wait_for(done, 1)
    assert not lock.locked()
