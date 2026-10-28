"""Missions executor supervision of one bounded dispatch attempt."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

import ppma.missions.executor as executor_module
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.execution import ExecutionState, StopDisposition, StopRequest, confirm_stop
from ppma.missions.executor import (
    MAX_PENDING_RESULTS,
    MAX_RETAINED_STATES,
    MissionExecutor,
    PendingResultOverflowError,
)
from ppma.missions.task_manager import ExecutionBinding, TaskInput


class WaitingHarness:
    """A fake bounded agent that waits until the executor cancels its run."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    @property
    def name(self) -> str:
        return "waiting-fake"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return _result(envelope.dispatch_id)


class ImmediateHarness:
    """A fake bounded agent that returns a successful proposal immediately."""

    @property
    def name(self) -> str:
        return "immediate-fake"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return _result(envelope.dispatch_id)


def _binding(workspace: Path) -> ExecutionBinding:
    return ExecutionBinding(
        DispatchEnvelope(
            dispatch_id="dispatch-1",
            goal="goal",
            completion_criteria=(),
            context=(),
            tool_scope=(),
            budget=Budget(max_wall_seconds=60),
            deadline=None,
            stop_conditions=(),
            workspace=workspace,
        ),
        "dispatch-1",
        "attempt-1",
    )


def _result(dispatch_id: str) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=DispatchOutcome.COMPLETED,
        report="done",
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="fake", model=None, at=datetime.now(UTC)),
    )


def _input() -> TaskInput:
    return TaskInput(
        task_id="task-1",
        owner_epoch=1,
        event_id="event-1",
        ledger_sequence=1,
        input_kind="event",
        content_ref="assignment-1",
        dispatch_id="dispatch-1",
        attempt_id="attempt-1",
    )


def test_inject_hands_input_to_the_sink_only_while_running(tmp_path: Path) -> None:
    """ADR-0044 §6.2 (#279): a live input reaches the injected channel during the attempt."""

    async def run() -> None:
        harness = WaitingHarness()
        delivered: list[tuple[str, tuple[str, str, str]]] = []

        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            return None

        async def sink(binding: ExecutionBinding, message: TaskInput) -> bool:
            delivered.append((binding.dispatch_id, message.delivery_key))
            return True

        executor = MissionExecutor(harness, report, input_sink=sink, stop_timeout=1)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(harness.started.wait(), timeout=1)
        assert await executor.inject("dispatch-1", "attempt-1", _input())
        assert delivered == [("dispatch-1", ("task-1", "event-1", "event"))]
        await executor.close()

    asyncio.run(run())


def test_inject_is_refused_once_the_attempt_has_stopped(tmp_path: Path) -> None:
    """A finished attempt takes no live input; the event waits for the next turn (§6.2)."""

    async def run() -> None:
        reported = asyncio.Event()

        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            reported.set()

        async def sink(_: ExecutionBinding, __: TaskInput) -> bool:
            raise AssertionError("a stopped attempt must not be offered input")

        executor = MissionExecutor(ImmediateHarness(), report, input_sink=sink)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(reported.wait(), timeout=1)
        assert not await executor.inject("dispatch-1", "attempt-1", _input())

    asyncio.run(run())


def test_confirmed_stop_cancels_run_and_stages_stopped_proposal(tmp_path: Path) -> None:
    async def run() -> None:
        harness = WaitingHarness()
        reported: list[DispatchResult] = []

        async def report(_: ExecutionBinding, result: DispatchResult) -> None:
            reported.append(result)

        executor = MissionExecutor(harness, report, stop_timeout=1)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(harness.started.wait(), timeout=1)
        request = StopRequest("control-1", "dispatch-1", "attempt-1")
        confirmation = await confirm_stop(executor, request, timeout=1, max_inspections=1)
        assert confirmation.confirmed
        assert await executor.inspect(request) is ExecutionState.STOPPED
        assert harness.cancelled
        assert len(reported) == 1
        assert reported[0].outcome is DispatchOutcome.STOPPED

    asyncio.run(run())


def test_start_refuses_duplicate_attempt_in_same_process(tmp_path: Path) -> None:
    async def run() -> None:
        harness = WaitingHarness()

        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            return None

        executor = MissionExecutor(harness, report)
        binding = _binding(tmp_path)
        await executor.start(binding)
        await harness.started.wait()
        with pytest.raises(RuntimeError, match="already exists"):
            await executor.start(binding)
        await executor.close()

    asyncio.run(run())


def test_unknown_attempt_is_never_reported_as_stopped(tmp_path: Path) -> None:
    async def run() -> None:
        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            return None

        executor = MissionExecutor(WaitingHarness(), report)
        request = StopRequest("control-1", "unknown-dispatch", "unknown-attempt")
        confirmation = await confirm_stop(executor, request, timeout=1, max_inspections=1)
        assert not confirmation.confirmed
        assert confirmation.state is ExecutionState.UNKNOWN

    asyncio.run(run())


def test_result_sink_failure_keeps_proposal_for_host_retry(tmp_path: Path) -> None:
    async def run() -> None:
        attempts = 0
        accepted: list[DispatchResult] = []
        submitted = asyncio.Event()

        async def report(_: ExecutionBinding, result: DispatchResult) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                submitted.set()
                raise ConnectionError("temporary Host outage")
            accepted.append(result)

        executor = MissionExecutor(ImmediateHarness(), report)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(submitted.wait(), timeout=2)
        assert await executor.retry_pending_results() == 1
        assert attempts == 2
        assert len(accepted) == 1
        assert accepted[0].outcome is DispatchOutcome.COMPLETED
        assert not executor._runs
        assert not executor._bindings

    asyncio.run(run())


def test_stop_confirms_ended_execution_without_cancelling_pending_proposal(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        submission_started = asyncio.Event()
        allow_submission = asyncio.Event()
        accepted: list[DispatchResult] = []

        async def report(_: ExecutionBinding, result: DispatchResult) -> None:
            submission_started.set()
            await allow_submission.wait()
            accepted.append(result)

        executor = MissionExecutor(ImmediateHarness(), report, stop_timeout=1)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(submission_started.wait(), timeout=1)
        request = StopRequest("control-1", "dispatch-1", "attempt-1")
        stopping = asyncio.create_task(executor.stop(request))
        await asyncio.sleep(0)
        assert stopping.done(), "physical stop must not wait for result review"
        assert not accepted
        assert executor._pending_results

        runs = tuple(executor._runs.values())
        allow_submission.set()
        acknowledgement = await asyncio.wait_for(stopping, timeout=1)
        await asyncio.gather(*runs)

        assert acknowledgement.disposition is StopDisposition.CONFIRMED_STOPPED
        assert len(accepted) == 1
        assert accepted[0].outcome is DispatchOutcome.COMPLETED
        assert not executor._pending_results

    asyncio.run(run())


def test_stopped_proposal_overflow_does_not_escape_confirmed_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        monkeypatch.setattr(executor_module, "MAX_PENDING_RESULTS", 1)

        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            raise ConnectionError("Host unavailable")

        harness = WaitingHarness()
        executor = MissionExecutor(harness, report, stop_timeout=1)
        await executor.start(_binding(tmp_path))
        await asyncio.wait_for(harness.started.wait(), timeout=1)

        other = _binding(tmp_path)
        other_binding = ExecutionBinding(
            replace(other.envelope, dispatch_id="dispatch-pending"),
            "dispatch-pending",
            "attempt-pending",
        )
        assert not await executor._send_result(other_binding, _result("dispatch-pending"))

        request = StopRequest("control-1", "dispatch-1", "attempt-1")
        acknowledgement = await executor.stop(request)

        assert acknowledgement.disposition is StopDisposition.CONFIRMED_STOPPED
        assert await executor.inspect(request) is ExecutionState.STOPPED
        assert harness.cancelled
        assert len(executor._pending_results) == 1

    asyncio.run(run())


def test_finished_attempts_release_envelopes_and_keep_bounded_state(tmp_path: Path) -> None:
    async def run() -> None:
        completed = asyncio.Event()

        async def report(_: ExecutionBinding, __: DispatchResult) -> None:
            completed.set()

        executor = MissionExecutor(ImmediateHarness(), report)
        base = _binding(tmp_path)
        count = MAX_RETAINED_STATES + 8
        for index in range(count):
            completed.clear()
            dispatch_id = f"dispatch-{index}"
            attempt_id = f"attempt-{index}"
            envelope = replace(base.envelope, dispatch_id=dispatch_id)
            await executor.start(ExecutionBinding(envelope, dispatch_id, attempt_id))
            await asyncio.wait_for(completed.wait(), timeout=2)
        await asyncio.sleep(0)
        assert not executor._runs
        assert not executor._bindings
        assert len(executor._states) <= MAX_RETAINED_STATES

    asyncio.run(run())


def test_pending_result_queue_is_bounded_and_reports_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        async def fail(_: ExecutionBinding, __: DispatchResult) -> None:
            raise ConnectionError("Host unavailable")

        monkeypatch.setattr(executor_module, "MAX_PENDING_RESULTS", 2)
        executor = MissionExecutor(ImmediateHarness(), fail)
        base = _binding(tmp_path)
        for index in range(2):
            dispatch_id = f"dispatch-{index}"
            attempt_id = f"attempt-{index}"
            envelope = replace(base.envelope, dispatch_id=dispatch_id)
            binding = ExecutionBinding(envelope, dispatch_id, attempt_id)
            assert not await executor._send_result(binding, _result(dispatch_id))
        assert len(executor._pending_results) == 2

        dispatch_id = "dispatch-overflow"
        attempt_id = "attempt-overflow"
        binding = ExecutionBinding(
            replace(base.envelope, dispatch_id=dispatch_id), dispatch_id, attempt_id
        )
        with pytest.raises(PendingResultOverflowError, match="queue is full"):
            await executor._send_result(binding, _result(dispatch_id))
        assert len(executor._pending_results) == 2
        with pytest.raises(PendingResultOverflowError, match="capacity is full"):
            await executor.start(binding)
        assert not executor._runs
        assert MAX_PENDING_RESULTS > 0

    asyncio.run(run())
