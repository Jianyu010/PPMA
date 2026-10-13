"""Tests for the shared/exclusive generation lease in ``ppma.runtime.demo.controller`` (PPMA#167).

Finite requests share the lease and run concurrently; ``start``/``stop``/``reset`` take it
exclusively, waiting for the leases in flight and blocking new ones (writer preference).
"""

import asyncio
from collections.abc import Callable
from typing import Any, cast

import anyio
import pytest

from ppma.runtime.demo.clock import DemoClock
from ppma.runtime.demo.controller import DemoController, Generation
from ppma.runtime.demo.tap import DemoTap


class _FakeRuntime:
    """A stand-in Runtime that only records start/stop."""

    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1


def _factory(epoch: str, clock: DemoClock, tap: DemoTap) -> Generation:
    """Build a bare generation for the lease tests; only ``runtime`` is exercised."""
    return Generation(
        epoch=epoch,
        clock=clock,
        runtime=cast(Any, _FakeRuntime()),
        core=cast(Any, None),
        views=cast(Any, None),
        tap=tap,
        activity=cast(Any, None),
    )


def _controller() -> DemoController:
    return DemoController(_factory)


async def _until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    """Yield until ``predicate`` holds, failing the test rather than hanging."""
    with anyio.fail_after(timeout):
        while not predicate():
            await asyncio.sleep(0)


@pytest.mark.anyio
async def test_two_shared_leases_overlap() -> None:
    controller = _controller()
    order: list[str] = []
    release = asyncio.Event()

    async def hold(tag: str, *, wait: bool) -> None:
        async with controller.lease():
            order.append(f"{tag}:in")
            if wait:
                await release.wait()
            order.append(f"{tag}:out")

    holding = asyncio.create_task(hold("a", wait=True))
    await _until(lambda: order == ["a:in"])

    overlapping = asyncio.create_task(hold("b", wait=False))
    await _until(lambda: "b:out" in order)
    assert "a:out" not in order  # b finished while a still held the shared lease

    release.set()
    await holding
    await overlapping
    assert order == ["a:in", "b:in", "b:out", "a:out"]


@pytest.mark.anyio
async def test_reset_waits_for_a_shared_lease_and_blocks_new_ones() -> None:
    controller = _controller()
    old = controller.current
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hold() -> None:
        async with controller.lease():
            entered.set()
            await release.wait()

    holding = asyncio.create_task(hold())
    await entered.wait()

    resetting = asyncio.create_task(controller.reset())
    await asyncio.sleep(0)
    assert not resetting.done()
    assert controller.current is old

    late_entered = asyncio.Event()

    async def late() -> None:
        async with controller.lease():
            late_entered.set()

    late_lease = asyncio.create_task(late())
    await asyncio.sleep(0)
    assert not late_entered.is_set()  # a new shared lease waits while reset is pending

    release.set()
    await holding
    await resetting
    await late_lease
    assert late_entered.is_set()
    assert controller.current is not old


@pytest.mark.anyio
async def test_a_cancelled_exclusive_waiter_releases_the_shared_leases_it_held_back() -> None:
    from ppma.runtime.demo.controller import _LeaseLock

    lock = _LeaseLock()
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_shared() -> None:  # e.g. a long clock move
        async with lock.shared():
            held.set()
            await release.wait()

    async def quick_shared() -> None:  # e.g. a status poll
        async with lock.shared():
            pass

    async def take_exclusive() -> None:  # e.g. a reset
        async with lock.exclusive():
            pass

    holder = asyncio.create_task(hold_shared())
    await held.wait()
    waiter = asyncio.create_task(take_exclusive())
    await asyncio.sleep(0.01)  # the exclusive waiter now holds new shared leases back
    late = asyncio.create_task(quick_shared())
    await asyncio.sleep(0.01)
    assert not late.done()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    # The poll must get through while the long holder still holds its lease.
    await asyncio.wait_for(late, 1.0)
    assert not holder.done()
    release.set()
    await asyncio.wait_for(holder, 1.0)
