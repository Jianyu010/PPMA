"""Per-beat live accounting, inherited task attribution and reset isolation (#263)."""

import asyncio

import pytest

from ppma.hyper_agent.ports import Usage
from ppma.hyper_agent.ports.calls import ModelCall, observe_calls, report_call
from ppma.runtime.demo.metrics import CallTotals, DemoMetrics


def test_beats_report_elapsed_budget_and_keep_replay_out_of_live_totals() -> None:
    now = [0.0]
    metrics = DemoMetrics(monotonic=lambda: now[0])
    metrics.start_beat("s", "lunch", 120)
    activity = CallTotals()
    observer = metrics.observer("s", "clock", activity)
    observer(
        ModelCall(
            "memory.interpret",
            Usage(
                calls=1,
                reported_calls=1,
                input_tokens=10,
                output_tokens=5,
                reasoning_tokens=0,
                wall_seconds=2,
            ),
        )
    )
    observer(ModelCall("surface.action", Usage(calls=1, wall_seconds=11), status="timeout"))
    observer(ModelCall("surface.action", Usage(calls=3, output_tokens=100), replay=True))
    now[0] = 121
    metrics.end_beat("s", "lunch")
    now[0] = 1000
    beat = metrics.snapshot("s")["beats"]["lunch"]
    assert beat["elapsed_seconds"] == 121
    assert beat["within_budget"] is False
    assert beat["calls"] == 2
    assert beat["reported_calls"] == 1
    assert beat["reasoning_tokens"] is None
    assert beat["wall_seconds"] == 13
    assert beat["slow_calls"] == 1
    assert beat["failures"] == 1
    assert beat["recorded_usage"]["calls"] == 3
    assert activity.render()["calls"] == 2
    assert DemoMetrics().snapshot("s")["take"] is None


@pytest.mark.anyio
async def test_concurrent_spaces_and_child_tasks_keep_their_observer() -> None:
    metrics = DemoMetrics()
    metrics.start_beat("a", "lunch")
    metrics.start_beat("b", "history")

    async def child() -> None:
        await asyncio.sleep(0)
        report_call(ModelCall("dispatch.run", Usage(calls=1, input_tokens=7)))

    async def run(space: str) -> None:
        with observe_calls(metrics.observer(space, "clock", CallTotals())):
            task = asyncio.create_task(child())
        await task

    await asyncio.gather(run("a"), run("b"))
    assert metrics.snapshot("a")["beats"]["lunch"]["input_tokens"] == 7
    assert metrics.snapshot("b")["beats"]["history"]["calls"] == 1
    report_call(ModelCall("outside", Usage(calls=100)))
    assert metrics.snapshot("a")["take"]["calls"] == 1


def test_beat_state_rejects_duplicate_or_mismatched_markers() -> None:
    metrics = DemoMetrics()
    metrics.start_beat("a", "first")
    with pytest.raises(ValueError, match="end the current beat"):
        metrics.start_beat("a", "second")
    with pytest.raises(ValueError, match="not active"):
        metrics.end_beat("a", "second")
    metrics.end_beat("a", "first")
    with pytest.raises(ValueError, match="unique"):
        metrics.start_beat("a", "first")
