"""Tests for ``ppma.runtime.lanes`` — per-lane queues and their worker pools."""

import asyncio
import gc
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import pytest

from ppma.epistemic.commit import Applied
from ppma.epistemic.core import Handled
from ppma.epistemic.decisions import ActivationDecision, DecisionKind
from ppma.epistemic.triggers import BACKGROUND, Profile, TimerTrigger, Trigger
from ppma.runtime.lanes import Lane, LaneItem

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)

Handler = Callable[[Trigger, Profile, Callable[[str], Awaitable[None]] | None], Awaitable[Handled]]


def _handled(decision_id: str) -> Handled:
    return Handled(
        decision=ActivationDecision(
            decision_id=decision_id, kind=DecisionKind.NOOP, rationale="test", basis=()
        ),
        applied=Applied(version=1, commands=(), events=()),
    )


def _item(timer_id: str) -> LaneItem:
    return LaneItem(trigger=TimerTrigger(space="s1", timer_id=timer_id, fired_at=_NOW))


@pytest.mark.anyio
async def test_lane_processes_every_submitted_item() -> None:
    seen: list[str] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        seen.append(trigger.timer_id)
        return _handled("d0")

    lane = Lane("test", BACKGROUND, 2, handler)
    await lane.start()
    first = lane.submit(_item("t1"))
    second = lane.submit(_item("t2"))

    assert (await first).decision.decision_id == "d0"
    assert (await second).decision.decision_id == "d0"
    await lane.stop()

    assert sorted(seen) == ["t1", "t2"]


@pytest.mark.anyio
async def test_handler_failure_fails_the_future_but_the_worker_keeps_running() -> None:
    calls = 0

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return _handled("d1")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()

    failed = lane.submit(_item("t1"))
    with pytest.raises(RuntimeError, match="boom"):
        await failed

    recovered = await lane.submit(_item("t2"))
    await lane.stop()

    assert recovered.decision.decision_id == "d1"
    assert calls == 2


@pytest.mark.anyio
async def test_stop_cancels_queued_and_inflight_futures() -> None:
    started = asyncio.Event()

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        if trigger.timer_id == "inflight":
            started.set()
            await asyncio.sleep(3600)
        return _handled("d0")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()
    inflight = lane.submit(_item("inflight"))
    await started.wait()
    queued = lane.submit(_item("queued"))
    await lane.stop()

    assert inflight.cancelled()
    assert queued.cancelled()


@pytest.mark.anyio
async def test_detached_failure_emits_no_never_retrieved_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        raise RuntimeError("boom")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()
    try:
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            lane.submit_detached(_item("t1"))
            lane.submit_detached(_item("t2"))
            for _ in range(1000):
                if calls == 2:
                    break
                await asyncio.sleep(0.005)
            await asyncio.sleep(0)
            gc.collect()
            await asyncio.sleep(0)
    finally:
        await lane.stop()

    assert calls == 2
    assert not any("never retrieved" in record.getMessage() for record in caplog.records)
