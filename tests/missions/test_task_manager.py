"""Task-manager snapshot and execution-control coordination."""

import asyncio
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope
from ppma.missions.execution import (
    ExecutionState,
    StopAcknowledgement,
    StopDisposition,
    StopRequest,
)
from ppma.missions.proxy import MissionProxy
from ppma.missions.task_manager import (
    AttemptReference,
    ControlOperation,
    ControlResultKind,
    ExecutionBinding,
    InputDisposition,
    TaskControl,
    TaskControlResult,
    TaskInput,
    TaskLifecycle,
    TaskManager,
    TaskSnapshot,
)


class FakeExecution:
    """Record starts/stops and inspect one configurable sequence of states."""

    def __init__(self, states: tuple[ExecutionState, ...] = ()) -> None:
        self.states = list(states)
        self.starts: list[ExecutionBinding] = []
        self.stops: list[StopRequest] = []
        self.inspections: list[StopRequest] = []
        self.inputs: list[tuple[str, str, object]] = []
        self.stop_disposition = StopDisposition.ACCEPTED

    async def start(self, binding: ExecutionBinding) -> None:
        self.starts.append(binding)

    async def stop(self, request: StopRequest) -> StopAcknowledgement:
        self.stops.append(request)
        return StopAcknowledgement(
            request.control_id,
            request.dispatch_id,
            request.attempt_id,
            self.stop_disposition,
        )

    async def inspect(self, request: StopRequest) -> ExecutionState:
        self.inspections.append(request)
        return self.states.pop(0) if self.states else ExecutionState.UNKNOWN

    async def inject(self, dispatch_id: str, attempt_id: str, message: object) -> bool:
        self.inputs.append((dispatch_id, attempt_id, message))
        return True


def _snapshot(
    lifecycle: TaskLifecycle = TaskLifecycle.READY,
    *,
    revision: int = 1,
    epoch: int = 1,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    last_control_id: str | None = None,
    can_inject: bool = False,
    attempt_owner_epoch: int | None = None,
    retained_attempts: tuple[AttemptReference, ...] = (),
) -> TaskSnapshot:
    return TaskSnapshot(
        "space-1",
        "task-1",
        revision,
        epoch,
        lifecycle,
        dispatch_id,
        attempt_id,
        last_control_id,
        can_inject,
        attempt_owner_epoch,
        retained_attempts,
    )


def _binding(tmp_path: Path) -> ExecutionBinding:
    envelope = DispatchEnvelope(
        dispatch_id="dispatch-2",
        goal="work",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=30),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    return ExecutionBinding(envelope, "dispatch-2", "attempt-2")


def _control(
    operation: ControlOperation,
    *,
    revision: int = 1,
    epoch: int = 1,
    binding: ExecutionBinding | None = None,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    control_id: str = "control-1",
) -> TaskControl:
    return TaskControl(
        control_id,
        operation,
        "space-1",
        "task-1",
        revision,
        epoch,
        binding,
        dispatch_id,
        attempt_id,
        commit_ref="commit:revoke" if operation is ControlOperation.REVOKE else None,
    )


async def _no_wait(_: float) -> None:
    return None


def test_snapshot_cache_rejects_stale_and_conflicting_same_revision() -> None:
    manager = TaskManager(FakeExecution(), report=_record)
    assert manager.apply_snapshot(_snapshot(revision=2))
    assert not manager.apply_snapshot(_snapshot(revision=1))
    assert not manager.apply_snapshot(_snapshot(TaskLifecycle.RUNNING, revision=2))


async def _record(_: object) -> None:
    return None


def test_start_requires_authorized_snapshot_and_deduplicates_control(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(_snapshot())
        binding = _binding(tmp_path)
        control = _control(ControlOperation.START, binding=binding)
        first = await manager.handle(control)
        second = await manager.handle(control)
        assert first.kind is ControlResultKind.APPLIED
        assert second == first
        assert execution.starts == [binding]

    asyncio.run(run())


def test_completed_snapshot_releases_attempt_for_the_next_bounded_dispatch(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(
            _snapshot(TaskLifecycle.RUNNING, dispatch_id="dispatch-1", attempt_id="attempt-1")
        )
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.COMPLETED,
                revision=2,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
            )
        )
        manager.apply_snapshot(_snapshot(TaskLifecycle.READY, revision=3))
        result = await manager.handle(
            _control(ControlOperation.START, revision=3, binding=_binding(tmp_path))
        )
        assert result.kind is ControlResultKind.APPLIED
        assert len(execution.starts) == 1

    asyncio.run(run())


def test_paused_or_terminal_snapshot_without_binding_does_not_confirm_prior_attempts(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        for lifecycle in (
            TaskLifecycle.PAUSED,
            TaskLifecycle.COMPLETED,
            TaskLifecycle.FAILED,
        ):
            execution = FakeExecution()
            manager = TaskManager(execution, report=_record)
            manager.apply_snapshot(
                _snapshot(
                    TaskLifecycle.RUNNING,
                    dispatch_id="dispatch-old",
                    attempt_id="attempt-old",
                )
            )
            manager.apply_snapshot(_snapshot(lifecycle, revision=2))
            manager.apply_snapshot(_snapshot(TaskLifecycle.READY, revision=3))
            result = await manager.handle(
                _control(ControlOperation.START, revision=3, binding=_binding(tmp_path))
            )
            assert result.kind is ControlResultKind.UNKNOWN
            assert result.reason == "prior execution attempt is not reconciled"
            assert not execution.starts

    asyncio.run(run())


def test_retryable_control_rejections_are_re_evaluated_after_snapshot_arrives(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        reports: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            reports.append(result)

        execution = FakeExecution()
        manager = TaskManager(execution, report=report)
        control = _control(ControlOperation.START, binding=_binding(tmp_path))
        first = await manager.handle(control)
        assert first.kind is ControlResultKind.UNKNOWN
        manager.apply_snapshot(_snapshot())
        second = await manager.handle(control)
        assert second.kind is ControlResultKind.APPLIED
        assert len(execution.starts) == 1
        assert len(reports) == 2

    asyncio.run(run())


def test_rejected_control_is_reported_once() -> None:
    async def run() -> None:
        reports: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            reports.append(result)

        manager = TaskManager(FakeExecution(), report=report)
        manager.apply_snapshot(_snapshot(TaskLifecycle.RUNNING))
        result = await manager.handle(_control(ControlOperation.START, binding=_binding(Path("."))))
        assert result.kind is ControlResultKind.STALE
        assert len(reports) == 1

    asyncio.run(run())


def test_control_revision_behind_snapshot_is_retryable(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(_snapshot(revision=1))
        control = _control(ControlOperation.START, revision=2, binding=_binding(tmp_path))
        assert (await manager.handle(control)).kind is ControlResultKind.UNKNOWN
        manager.apply_snapshot(_snapshot(revision=2))
        assert (await manager.handle(control)).kind is ControlResultKind.APPLIED
        assert len(execution.starts) == 1

    asyncio.run(run())


def test_same_control_id_with_changed_body_is_rejected_without_restarting(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(_snapshot())
        first_binding = _binding(tmp_path)
        first = _control(ControlOperation.START, binding=first_binding)
        await manager.handle(first)
        changed = _control(
            ControlOperation.START,
            binding=ExecutionBinding(
                DispatchEnvelope(
                    dispatch_id="dispatch-other",
                    goal="other",
                    completion_criteria=(),
                    context=(),
                    tool_scope=(),
                    budget=Budget(max_wall_seconds=30),
                    deadline=None,
                    stop_conditions=(),
                    workspace=tmp_path,
                ),
                "dispatch-other",
                "attempt-other",
            ),
        )
        result = await manager.handle(changed)
        assert result.kind is ControlResultKind.FAILED
        assert result.reason == "control ID conflicts with an earlier request"
        assert len(execution.starts) == 1

    asyncio.run(run())


def test_stale_attempt_cannot_pause_current_execution() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING, dispatch_id="dispatch-current", attempt_id="attempt-current"
            )
        )
        result = await manager.handle(
            _control(
                ControlOperation.PAUSE,
                dispatch_id="dispatch-old",
                attempt_id="attempt-old",
            )
        )
        assert result.kind is ControlResultKind.STALE
        assert not execution.stops

    asyncio.run(run())


def test_pause_reports_confirmation_without_mutating_committed_snapshot() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.RUNNING, ExecutionState.STOPPED))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        snapshot = _snapshot(
            TaskLifecycle.PAUSING, dispatch_id="dispatch-1", attempt_id="attempt-1"
        )
        manager.apply_snapshot(snapshot)
        result = await manager.handle(
            _control(
                ControlOperation.PAUSE,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
            )
        )
        assert result.kind is ControlResultKind.STOPPED
        assert result.stop_confirmation is not None
        assert result.stop_confirmation.confirmed
        assert manager.snapshot("space-1", "task-1") is snapshot

    asyncio.run(run())


def test_pause_replay_with_last_applied_id_still_confirms_stop() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.PAUSING,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                last_control_id="control-1",
            )
        )
        result = await manager.handle(
            _control(
                ControlOperation.PAUSE,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
            )
        )
        assert result.kind is ControlResultKind.STOPPED
        assert result.stop_confirmation is not None
        assert result.stop_confirmation.confirmed
        assert execution.stops == [StopRequest("control-1", "dispatch-1", "attempt-1")]

    asyncio.run(run())


def test_live_input_is_deferred_while_stop_confirmation_is_pending() -> None:
    async def run() -> None:
        class SlowStop(FakeExecution):
            def __init__(self) -> None:
                super().__init__()
                self.stop_started = asyncio.Event()
                self.allow_stop = asyncio.Event()

            async def stop(self, request: StopRequest) -> StopAcknowledgement:
                self.stop_started.set()
                await self.allow_stop.wait()
                return StopAcknowledgement(
                    request.control_id,
                    request.dispatch_id,
                    request.attempt_id,
                    StopDisposition.CONFIRMED_STOPPED,
                )

        execution = SlowStop()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        pause = asyncio.create_task(
            manager.handle(
                _control(
                    ControlOperation.PAUSE,
                    dispatch_id="dispatch-1",
                    attempt_id="attempt-1",
                )
            )
        )
        await execution.stop_started.wait()
        message = TaskInput(
            "task-1", 1, "event-slow", 110, "observation", "ref:slow", "dispatch-1", "attempt-1"
        )
        result = await asyncio.wait_for(manager.deliver_input("space-1", message), timeout=1)
        assert result.disposition is InputDisposition.DEFERRED
        assert not execution.inputs
        execution.allow_stop.set()
        assert (await pause).kind is ControlResultKind.STOPPED

    asyncio.run(run())


def test_revoke_is_task_scoped_and_unknown_stop_stays_unconfirmed() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.UNKNOWN,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait, stop_max_inspections=0)
        manager.apply_snapshot(
            _snapshot(TaskLifecycle.RUNNING, dispatch_id="dispatch-1", attempt_id="attempt-1")
        )
        manager.apply_snapshot(_snapshot(TaskLifecycle.REVOKED, revision=2, epoch=2))
        result = await manager.handle(_control(ControlOperation.REVOKE, revision=2))
        assert result.kind is ControlResultKind.UNKNOWN
        assert len(result.attempt_dispositions) == 1
        assert not result.attempt_dispositions[0].confirmation.confirmed
        assert execution.stops[0].attempt_id == "attempt-1"

    asyncio.run(run())


def test_revoke_still_reconciles_attempt_when_snapshot_is_terminal() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.COMPLETED,
                revision=2,
                epoch=2,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                attempt_owner_epoch=1,
            )
        )
        result = await manager.handle(_control(ControlOperation.REVOKE, revision=2))
        assert result.kind is ControlResultKind.STOPPED
        assert len(result.attempt_dispositions) == 1
        assert result.attempt_dispositions[0].attempt_id == "attempt-1"
        assert result.attempt_dispositions[0].confirmation.confirmed
        assert not execution.stops

    asyncio.run(run())


def test_revoked_epoch_cannot_start_another_attempt(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.UNKNOWN,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait, stop_max_inspections=0)
        manager.apply_snapshot(
            _snapshot(TaskLifecycle.RUNNING, dispatch_id="dispatch-1", attempt_id="attempt-1")
        )
        manager.apply_snapshot(_snapshot(TaskLifecycle.REVOKED, revision=2, epoch=2))
        await manager.handle(_control(ControlOperation.REVOKE, revision=2))
        manager.apply_snapshot(_snapshot(TaskLifecycle.READY, revision=3, epoch=3))
        result = await manager.handle(
            _control(
                ControlOperation.START,
                revision=3,
                epoch=3,
                binding=_binding(tmp_path),
                control_id="control-2",
            )
        )
        assert result.kind is ControlResultKind.UNKNOWN
        assert result.reason == "prior execution attempt is not reconciled"
        assert not execution.starts

    asyncio.run(run())


def test_committed_snapshot_last_control_prevents_restarting_attempt(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(_snapshot(last_control_id="control-1"))
        result = await manager.handle(_control(ControlOperation.START, binding=_binding(tmp_path)))
        assert result.kind is ControlResultKind.APPLIED
        assert result.reason == "already applied according to committed snapshot"
        assert not execution.starts

    asyncio.run(run())


def test_live_input_is_deduplicated_and_receipt_does_not_claim_processing() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        message = TaskInput(
            "task-1",
            1,
            "event-1",
            100,
            "observation",
            "resource://evidence/1",
            "dispatch-1",
            "attempt-1",
        )
        result = await manager.deliver_input("space-1", message)
        duplicate = await manager.deliver_input("space-1", message)
        assert result.disposition is InputDisposition.RECEIVED
        assert duplicate.duplicate
        assert len(execution.inputs) == 1
        assert execution.inputs[0][2] is message

    asyncio.run(run())


def test_input_rejection_for_missing_snapshot_is_retryable() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        message = TaskInput("task-1", 1, "event-before-snapshot", 109, "observation", "ref:before")
        first = await manager.deliver_input("space-1", message)
        assert first.disposition is InputDisposition.REJECTED
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                can_inject=True,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
            )
        )
        retried = await manager.deliver_input("space-1", message)
        assert retried.disposition is InputDisposition.DEFERRED

    asyncio.run(run())


def test_input_binding_mismatch_is_rechecked_after_snapshot_catches_up() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                dispatch_id="dispatch-old",
                attempt_id="attempt-old",
                can_inject=True,
            )
        )
        message = TaskInput(
            "task-1",
            1,
            "event-ahead",
            120,
            "observation",
            "ref:ahead",
            "dispatch-new",
            "attempt-new",
        )
        first = await manager.deliver_input("space-1", message)
        assert first.disposition is InputDisposition.REJECTED
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                revision=2,
                dispatch_id="dispatch-new",
                attempt_id="attempt-new",
                can_inject=True,
            )
        )
        retried = await manager.deliver_input("space-1", message)
        assert retried.disposition is InputDisposition.RECEIVED
        assert not retried.duplicate
        assert len(execution.inputs) == 1

    asyncio.run(run())


def test_pending_input_can_be_reassigned_after_owner_epoch_advances() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                epoch=5,
                dispatch_id="dispatch-old",
                attempt_id="attempt-old",
            )
        )
        old_delivery = TaskInput(
            "task-1",
            5,
            "event-pending",
            122,
            "observation",
            "ref:pending",
            "dispatch-old",
            "attempt-old",
        )
        first = await manager.deliver_input("space-1", old_delivery)
        assert first.disposition is InputDisposition.DEFERRED

        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                revision=2,
                epoch=6,
                dispatch_id="dispatch-new",
                attempt_id="attempt-new",
                can_inject=True,
            )
        )
        new_delivery = TaskInput(
            "task-1",
            6,
            "event-pending",
            122,
            "observation",
            "ref:pending",
            "dispatch-new",
            "attempt-new",
        )
        retried = await manager.deliver_input("space-1", new_delivery)
        duplicate = await manager.deliver_input("space-1", new_delivery)
        assert retried.disposition is InputDisposition.RECEIVED
        assert not retried.duplicate
        assert duplicate.disposition is InputDisposition.RECEIVED
        assert duplicate.duplicate
        assert len(execution.inputs) == 1

    asyncio.run(run())


def test_snapshot_restores_all_retained_attempts_for_epoch_revoke() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.STOPPED, ExecutionState.STOPPED))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        restored = _snapshot(
            TaskLifecycle.REVOKED,
            revision=4,
            epoch=6,
            retained_attempts=(
                AttemptReference(5, "dispatch-5a", "attempt-5a"),
                AttemptReference(5, "dispatch-5b", "attempt-5b"),
                AttemptReference(6, "dispatch-6", "attempt-6"),
            ),
        )
        assert manager.apply_snapshot(restored)

        result = await manager.handle(_control(ControlOperation.REVOKE, revision=4, epoch=5))
        assert result.kind is ControlResultKind.STOPPED
        assert [request.dispatch_id for request in execution.stops] == [
            "dispatch-5a",
            "dispatch-5b",
        ]
        assert {(item.owner_epoch, item.dispatch_id) for item in result.attempt_dispositions} == {
            (5, "dispatch-5a"),
            (5, "dispatch-5b"),
        }

    asyncio.run(run())


def test_terminal_snapshot_does_not_confirm_retained_old_epoch_attempts() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_record, sleep=_no_wait)
        assert manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.COMPLETED,
                revision=4,
                epoch=6,
                dispatch_id="dispatch-6",
                attempt_id="attempt-6",
                retained_attempts=(AttemptReference(5, "dispatch-5", "attempt-5"),),
            )
        )

        result = await manager.handle(_control(ControlOperation.REVOKE, revision=4, epoch=5))

        assert result.kind is ControlResultKind.STOPPED
        assert [request.dispatch_id for request in execution.stops] == ["dispatch-5"]
        assert result.attempt_dispositions[0].confirmation.confirmed

    asyncio.run(run())


def test_failed_snapshot_keeps_bound_attempt_unconfirmed_until_revoke() -> None:
    async def run() -> None:
        execution = FakeExecution((ExecutionState.UNKNOWN,))
        manager = TaskManager(
            execution,
            report=_record,
            sleep=_no_wait,
            stop_max_inspections=0,
        )
        assert manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.FAILED,
                revision=4,
                epoch=2,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                attempt_owner_epoch=1,
            )
        )

        result = await manager.handle(_control(ControlOperation.REVOKE, revision=4, epoch=1))

        assert result.kind is ControlResultKind.UNKNOWN
        assert [request.dispatch_id for request in execution.stops] == ["dispatch-1"]
        assert not result.attempt_dispositions[0].confirmation.confirmed

    asyncio.run(run())


def test_same_revision_snapshot_merges_only_additional_attempt_evidence() -> None:
    manager = TaskManager(FakeExecution(), report=_record)
    first_attempt = AttemptReference(5, "dispatch-5a", "attempt-5a")
    second_attempt = AttemptReference(5, "dispatch-5b", "attempt-5b")
    first = _snapshot(
        TaskLifecycle.REVOKED,
        revision=4,
        epoch=6,
        retained_attempts=(first_attempt,),
    )
    expanded = _snapshot(
        TaskLifecycle.REVOKED,
        revision=4,
        epoch=6,
        retained_attempts=(second_attempt,),
    )
    conflicting = _snapshot(
        TaskLifecycle.READY,
        revision=4,
        epoch=6,
        retained_attempts=(first_attempt, second_attempt),
    )
    assert manager.apply_snapshot(first)
    assert manager.apply_snapshot(expanded)
    applied = manager.snapshot("space-1", "task-1")
    assert applied is not None
    assert applied.retained_attempts == (first_attempt, second_attempt)
    assert not manager.apply_snapshot(conflicting)


def test_same_revision_snapshot_rejects_oversized_attempt_union_without_raising() -> None:
    manager = TaskManager(FakeExecution(), report=_record)
    first = _snapshot(
        TaskLifecycle.REVOKED,
        revision=4,
        epoch=1,
        retained_attempts=tuple(
            AttemptReference(0, f"dispatch-a-{index}", f"attempt-a-{index}") for index in range(80)
        ),
    )
    second = _snapshot(
        TaskLifecycle.REVOKED,
        revision=4,
        epoch=1,
        retained_attempts=tuple(
            AttemptReference(0, f"dispatch-b-{index}", f"attempt-b-{index}") for index in range(80)
        ),
    )

    assert manager.apply_snapshot(first)
    assert not manager.apply_snapshot(second)
    applied = manager.snapshot("space-1", "task-1")
    assert applied is not None
    assert applied.retained_attempts == first.retained_attempts


def test_snapshot_rejects_more_than_the_bounded_retained_attempts() -> None:
    attempts = tuple(
        AttemptReference(0, f"dispatch-{index}", f"attempt-{index}") for index in range(129)
    )
    with pytest.raises(ValueError, match="at most 128 attempts"):
        _snapshot(epoch=0, retained_attempts=attempts)

    bounded_list = attempts[:128]
    with pytest.raises(ValueError, match="at most 128 attempts"):
        _snapshot(
            epoch=0,
            dispatch_id="current-dispatch",
            attempt_id="current-attempt",
            retained_attempts=bounded_list,
        )


def test_resumed_snapshot_clears_a_failed_pause_stopping_marker() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(
            execution, report=_record, input_injector=execution, stop_max_inspections=0
        )
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.PAUSING,
                revision=2,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        pause = _control(
            ControlOperation.PAUSE,
            revision=2,
            dispatch_id="dispatch-1",
            attempt_id="attempt-1",
        )
        assert (await manager.handle(pause)).kind is ControlResultKind.UNKNOWN
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                revision=3,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        message = TaskInput(
            "task-1",
            1,
            "event-after-resume",
            121,
            "observation",
            "ref:resume",
            "dispatch-1",
            "attempt-1",
        )
        result = await manager.deliver_input("space-1", message)
        assert result.disposition is InputDisposition.RECEIVED
        assert len(execution.inputs) == 1

    asyncio.run(run())


def test_unsupported_live_input_is_deferred_and_retried_after_capability_change() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
            )
        )
        message = TaskInput(
            "task-1",
            1,
            "event-2",
            101,
            "observation",
            "resource://evidence/2",
            "dispatch-1",
            "attempt-1",
        )
        deferred = await manager.deliver_input("space-1", message)
        assert deferred.disposition is InputDisposition.DEFERRED
        assert not execution.inputs
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                revision=2,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        delivered = await manager.deliver_input("space-1", message)
        assert delivered.disposition is InputDisposition.RECEIVED
        assert len(execution.inputs) == 1

    asyncio.run(run())


def test_task_queued_input_stays_deferred_and_old_attempt_input_is_rejected() -> None:
    async def run() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_record, input_injector=execution)
        manager.apply_snapshot(
            _snapshot(
                TaskLifecycle.RUNNING,
                dispatch_id="dispatch-1",
                attempt_id="attempt-1",
                can_inject=True,
            )
        )
        queued = TaskInput("task-1", 1, "event-3", 102, "observation", "ref-3")
        stale = TaskInput(
            "task-1", 1, "event-4", 103, "observation", "ref-4", "dispatch-old", "attempt-old"
        )
        queued_result = await manager.deliver_input("space-1", queued)
        stale_result = await manager.deliver_input("space-1", stale)
        assert queued_result.disposition is InputDisposition.DEFERRED
        assert stale_result.disposition is InputDisposition.REJECTED
        assert not execution.inputs

    asyncio.run(run())


def test_proxy_acknowledges_committed_control_then_reports_manager_result(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        reported: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            reported.append(result)

        manager = TaskManager(execution, report=report)
        manager.apply_snapshot(_snapshot())
        proxy = MissionProxy(manager)
        receipt = await proxy.deliver_control(
            _control(ControlOperation.START, binding=_binding(tmp_path))
        )
        assert receipt.status == "received"
        assert not receipt.duplicate
        await proxy.drain()
        assert execution.starts
        assert len(reported) == 1
        assert reported[0].kind is ControlResultKind.APPLIED

    asyncio.run(run())


def test_proxy_rejects_same_id_control_with_different_body_while_in_flight(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        class BlockingExecution(FakeExecution):
            def __init__(self) -> None:
                super().__init__()
                self.started = asyncio.Event()
                self.allow_start = asyncio.Event()

            async def start(self, binding: ExecutionBinding) -> None:
                self.starts.append(binding)
                self.started.set()
                await self.allow_start.wait()

        execution = BlockingExecution()
        manager = TaskManager(execution, report=_record)
        manager.apply_snapshot(_snapshot())
        proxy = MissionProxy(manager)
        original = _control(ControlOperation.START, binding=_binding(tmp_path))
        accepted = await proxy.deliver_control(original)
        await execution.started.wait()

        duplicate = await proxy.deliver_control(original)
        conflicting = await proxy.deliver_control(
            _control(
                ControlOperation.START,
                binding=ExecutionBinding(
                    _binding(tmp_path).envelope,
                    "dispatch-2",
                    "attempt-different",
                ),
            )
        )
        assert accepted.status == "received"
        assert duplicate.status == "received"
        assert duplicate.duplicate
        assert conflicting.status == "rejected"
        assert conflicting.reason is not None
        assert conflicting.reason.startswith("idempotency_conflict:")
        assert len(execution.starts) == 1

        execution.allow_start.set()
        await proxy.drain()

    asyncio.run(run())


def test_proxy_done_callback_does_not_remove_a_replacement_control_task() -> None:
    async def run() -> None:
        manager = TaskManager(FakeExecution(), report=_record)
        proxy = MissionProxy(manager)

        async def result() -> TaskControlResult:
            return TaskControlResult("control", ControlResultKind.APPLIED, "task", 1)

        old = asyncio.create_task(result())
        await old

        async def replacement_result() -> TaskControlResult:
            await asyncio.Event().wait()
            return TaskControlResult("control", ControlResultKind.APPLIED, "task", 1)

        replacement = asyncio.create_task(replacement_result())
        key = ("space", "task", "control")
        proxy._controls[key] = replacement
        proxy._control_done(key, old)
        assert proxy._controls.get(key) is replacement
        replacement.cancel()
        await asyncio.gather(replacement, return_exceptions=True)

    asyncio.run(run())
