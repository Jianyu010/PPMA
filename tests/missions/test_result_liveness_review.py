"""PR #1477 F9: model-bound result delivery cannot serialize independent physical stops."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from ppma.missions.execution import StopDisposition, StopRequest
from ppma.missions.executor import MissionExecutor
from ppma.missions.task_manager import ExecutionBinding
from tests.missions.test_executor import _binding, _result


@pytest.mark.anyio
async def test_parked_result_does_not_block_another_attempt_stop(tmp_path: Path) -> None:
    parked, release, running = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class MixedHarness:
        name = "result-liveness-fake"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            if envelope.dispatch_id == "dispatch-1":
                return _result(envelope.dispatch_id)
            running.set()
            await asyncio.Event().wait()
            raise AssertionError("the second execution must be cancelled")

    stopped: list[str] = []

    async def sink(binding: ExecutionBinding, result: DispatchResult) -> None:
        if binding.dispatch_id == "dispatch-1":
            parked.set()
            await release.wait()
        else:
            stopped.append(binding.dispatch_id)

    executor = MissionExecutor(MixedHarness(), sink, stop_timeout=0.1)
    first = _binding(tmp_path)
    second = ExecutionBinding(
        replace(first.envelope, dispatch_id="dispatch-2"), "dispatch-2", "attempt-2"
    )
    try:
        await executor.start(first)
        await asyncio.wait_for(parked.wait(), 1)
        await executor.start(second)
        await asyncio.wait_for(running.wait(), 1)
        acknowledgement = await asyncio.wait_for(
            executor.stop(StopRequest("stop-2", "dispatch-2", "attempt-2")), 0.3
        )
        assert acknowledgement.disposition is StopDisposition.CONFIRMED_STOPPED
        assert stopped == ["dispatch-2"]
        assert not release.is_set(), "the blocked first sink was not needed to confirm stop"
        ended = await asyncio.wait_for(
            executor.stop(StopRequest("stop-1", "dispatch-1", "attempt-1")), 0.05
        )
        assert ended.disposition is StopDisposition.CONFIRMED_STOPPED
    finally:
        release.set()
        await executor.close()
