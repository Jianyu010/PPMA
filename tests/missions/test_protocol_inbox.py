"""Exercise the real Missions manager/proxy against the shared v0.1 boundary."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.common import mission_protocol as wire
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope
from ppma.missions.execution import ExecutionState, StopDisposition
from ppma.missions.inbox import MissionProtocolInbox
from ppma.missions.protocol import control_result_message, project_control, project_snapshot
from ppma.missions.proxy import MissionProxy
from ppma.missions.task_manager import (
    AttemptReference,
    ControlResultKind,
    TaskControlResult,
    TaskManager,
    TaskSnapshot,
)
from tests.missions.test_task_manager import FakeExecution

NOW = datetime(2026, 10, 23, tzinfo=UTC)
TASK, DISPATCH, ATTEMPT, MESSAGE, RESULT = (f"01JGF7V3B6Q0K3M5N7P9R1T00{i}" for i in range(5))


def _snapshot(
    *,
    epoch: int = 1,
    lifecycle: wire.TaskLifecycle = wire.TaskLifecycle.RUNNING,
    execution: wire.ExecutionCondition = wire.ExecutionCondition.RUNNING,
) -> wire.TaskSnapshot:
    return wire.TaskSnapshot(
        space="me",
        task_id=TASK,
        work_key="work",
        worker_key="worker",
        partition="partition",
        task_revision=2,
        owner_epoch=epoch,
        lifecycle=lifecycle,
        execution=execution,
        binding=wire.ExecutionBinding(
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            status=execution,
            status_sequence=0,
            start_revision=2,
        ),
        last_control_id="control",
    )


def _control(
    operation: wire.ControlOperation = wire.ControlOperation.START,
    *,
    epoch: int = 1,
) -> wire.CoreToMission:
    revoke = operation is wire.ControlOperation.REVOKE
    return wire.CoreToMission(
        message_id=MESSAGE,
        space="me",
        task_id=TASK,
        owner_epoch=epoch,
        task_revision=2,
        dispatch_id=None if revoke else DISPATCH,
        attempt_id=None if revoke else ATTEMPT,
        occurred_at=NOW,
        type="task.control",
        payload=wire.TaskControlPayload(
            operation=operation,
            control_id="control",
            commit_ref="commit:verified",
            spec=wire.TaskSpecUpdate(reason="update")
            if operation is wire.ControlOperation.UPDATE
            else None,
        ),
    )


def _envelope(tmp_path: Path) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id=DISPATCH,
        goal="work",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=10),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )


def test_snapshot_requires_original_epoch_and_preserves_retained_attempts() -> None:
    snapshot = _snapshot(epoch=6, lifecycle=wire.TaskLifecycle.REVOKED)
    reference = AttemptReference(5, DISPATCH, ATTEMPT)
    projected = project_snapshot(snapshot, binding_owner_epoch=5, retained_attempts=(reference,))
    assert projected.owner_epoch == 6
    assert projected.execution_epoch == 5
    assert projected.retained_attempts == (reference,)
    assert projected.last_applied_control_id is None
    with pytest.raises(ValueError, match="original owner epoch"):
        project_snapshot(snapshot, binding_owner_epoch=None, retained_attempts=())


def test_start_requires_matching_authorized_envelope(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="authorized envelope"):
        project_control(_control())
    envelope = _envelope(tmp_path)
    control = project_control(_control(), envelope=envelope)
    assert control.binding is not None
    assert control.binding.envelope is envelope


def test_real_manager_starts_once_and_retries_failed_result_submission(tmp_path: Path) -> None:
    async def run() -> None:
        execution = FakeExecution()
        proposals: list[wire.MissionToCore] = []
        request = _control()
        submissions = 0

        async def report(result: TaskControlResult) -> None:
            nonlocal submissions
            submissions += 1
            if submissions == 1:
                raise wire.MissionTransportError("gateway offline")
            proposals.append(
                control_result_message(request, result, message_id=RESULT, occurred_at=NOW)
            )

        proxy = MissionProxy(TaskManager(execution, report=report))

        async def snapshot(message: wire.CoreToMission) -> TaskSnapshot:
            return project_snapshot(
                _snapshot(execution=wire.ExecutionCondition.STARTING),
                binding_owner_epoch=1,
                retained_attempts=(),
                pending_start_control_id="control",
            )

        async def envelope(message: wire.CoreToMission) -> DispatchEnvelope:
            return _envelope(tmp_path)

        async def content(message: wire.CoreToMission) -> str:
            return "event:authorized"

        inbox: wire.MissionInbox = MissionProtocolInbox(
            proxy, snapshot=snapshot, envelope=envelope, content=content
        )
        assert (await inbox.deliver(request)).status is wire.DeliveryStatus.RECEIVED
        await proxy.drain()
        assert len(execution.starts) == 1
        assert not proposals
        assert (await inbox.deliver(request)).status is wire.DeliveryStatus.RECEIVED
        await proxy.drain()
        assert len(execution.starts) == 1
        assert submissions == 2
        assert len(proposals) == 1
        assert isinstance(proposals[0].payload, wire.ControlResultPayload)
        assert proposals[0].payload.result is wire.ControlResultValue.APPLIED
        assert proposals[0].payload.control_message_id == MESSAGE
        # Same transport ID with a different body must not authorize a second execution.
        changed = request.model_copy(
            update={"payload": request.payload.model_copy(update={"reason": "different"})}
        )
        refused = await inbox.deliver(changed)
        assert refused.error is not None
        assert refused.error.code is wire.MissionErrorCode.IDEMPOTENCY_CONFLICT

    asyncio.run(run())


def test_revoke_reports_old_epoch_and_each_retained_attempt() -> None:
    async def run() -> None:
        request = _control(wire.ControlOperation.REVOKE, epoch=5)
        execution = FakeExecution()
        execution.stop_disposition = StopDisposition.CONFIRMED_STOPPED
        proposals: list[wire.MissionToCore] = []

        async def report(result: TaskControlResult) -> None:
            proposals.append(
                control_result_message(request, result, message_id=RESULT, occurred_at=NOW)
            )

        manager = TaskManager(execution, report=report)
        second = AttemptReference(5, RESULT, MESSAGE)
        manager.apply_snapshot(
            project_snapshot(
                _snapshot(epoch=6, lifecycle=wire.TaskLifecycle.REVOKED),
                binding_owner_epoch=5,
                retained_attempts=(second,),
            )
        )
        await manager.handle(project_control(request))
        assert len(execution.stops) == 2
        proposal = proposals[0]
        assert proposal.owner_epoch == 5
        assert proposal.dispatch_id is None
        assert isinstance(proposal.payload, wire.ControlResultPayload)
        assert proposal.payload.result is wire.ControlResultValue.STOPPED
        assert {item.attempt_id for item in proposal.payload.attempts} == {ATTEMPT, MESSAGE}

    asyncio.run(run())


def test_unknown_stop_is_never_encoded_as_stopped() -> None:
    async def run() -> None:
        request = _control(wire.ControlOperation.PAUSE)
        execution = FakeExecution((ExecutionState.UNKNOWN,))
        proposals: list[wire.MissionToCore] = []

        async def report(result: TaskControlResult) -> None:
            proposals.append(
                control_result_message(request, result, message_id=RESULT, occurred_at=NOW)
            )

        manager = TaskManager(execution, report=report, stop_max_inspections=1)
        manager.apply_snapshot(
            project_snapshot(
                _snapshot(lifecycle=wire.TaskLifecycle.PAUSING),
                binding_owner_epoch=1,
                retained_attempts=(),
            )
        )
        await manager.handle(project_control(request))
        assert isinstance(proposals[0].payload, wire.ControlResultPayload)
        assert proposals[0].payload.result is wire.ControlResultValue.UNKNOWN

    asyncio.run(run())


def test_empty_revoke_reports_unknown_without_inventing_an_attempt() -> None:
    request = _control(wire.ControlOperation.REVOKE)
    result = TaskControlResult("control", ControlResultKind.UNKNOWN, TASK, 1)
    message = control_result_message(request, result, message_id=RESULT, occurred_at=NOW)
    assert isinstance(message.payload, wire.ControlResultPayload)
    assert message.payload.task_scoped
    assert message.payload.result is wire.ControlResultValue.UNKNOWN
    assert message.dispatch_id is None
    assert message.attempt_id is None
    assert wire.MissionToCore.model_validate_json(message.model_dump_json()) == message


def test_inbox_refuses_missing_capability_and_foreign_snapshot() -> None:
    async def run() -> None:
        async def report(result: TaskControlResult) -> None:
            raise AssertionError("refused delivery must not execute")

        async def snapshot(message: wire.CoreToMission) -> TaskSnapshot:
            return replace(
                project_snapshot(_snapshot(), binding_owner_epoch=1, retained_attempts=()),
                task_id=RESULT,
            )

        async def envelope(message: wire.CoreToMission) -> DispatchEnvelope:
            raise AssertionError("foreign snapshot must not resolve an envelope")

        async def content(message: wire.CoreToMission) -> str:
            raise AssertionError("foreign snapshot must not resolve content")

        inbox = MissionProtocolInbox(
            MissionProxy(TaskManager(FakeExecution(), report=report)),
            snapshot=snapshot,
            envelope=envelope,
            content=content,
        )
        refused = await inbox.deliver(_control())
        assert refused.error is not None
        assert refused.error.code is wire.MissionErrorCode.INVALID_MESSAGE
        refused = await inbox.deliver(_control(wire.ControlOperation.UPDATE))
        assert refused.error is not None
        assert refused.error.code is wire.MissionErrorCode.INVALID_MESSAGE

    asyncio.run(run())


def test_pending_start_does_not_allow_another_control_to_run_the_same_attempt(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        execution = FakeExecution()
        results: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            results.append(result)

        manager = TaskManager(execution, report=report)
        snapshot = project_snapshot(
            _snapshot(execution=wire.ExecutionCondition.STARTING),
            binding_owner_epoch=1,
            retained_attempts=(),
            pending_start_control_id="control",
        )
        manager.apply_snapshot(snapshot)
        # The snapshot alone cannot execute, even though Core already committed RUNNING.
        assert not execution.starts
        control = project_control(_control(), envelope=_envelope(tmp_path))
        await manager.handle(control)
        assert len(execution.starts) == 1
        # Operational status can advance starting -> running without a task revision change.
        assert manager.apply_snapshot(replace(snapshot, pending_start_control_id=None))
        manager.apply_snapshot(replace(snapshot, task_revision=3, pending_start_control_id="next"))
        result = await manager.handle(replace(control, control_id="next", task_revision=3))
        assert result.kind is ControlResultKind.UNKNOWN
        assert len(execution.starts) == 1

    asyncio.run(run())


def test_input_receipt_keeps_hosts_delivery_key_without_claiming_processed() -> None:
    async def run() -> None:
        async def report(result: TaskControlResult) -> None:
            raise AssertionError("input receipt is not a control result")

        execution = FakeExecution()
        proxy = MissionProxy(TaskManager(execution, report=report, input_injector=execution))

        async def snapshot(message: wire.CoreToMission) -> TaskSnapshot:
            original = _snapshot()
            assert original.binding is not None
            current = original.model_copy(
                update={
                    "binding": original.binding.model_copy(
                        update={"capabilities": wire.ExecutionCapabilities(inject=True)}
                    )
                }
            )
            return project_snapshot(current, binding_owner_epoch=1, retained_attempts=())

        async def envelope(message: wire.CoreToMission) -> DispatchEnvelope:
            raise AssertionError("input must not start execution")

        async def content(message: wire.CoreToMission) -> str:
            return "event:authorized"

        inbox = MissionProtocolInbox(proxy, snapshot=snapshot, envelope=envelope, content=content)
        request = wire.CoreToMission(
            message_id=MESSAGE,
            space="me",
            task_id=TASK,
            task_revision=2,
            owner_epoch=1,
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            occurred_at=NOW,
            type="event.input",
            payload=wire.EventInputPayload(
                delivery_key="mission_inputs/task/event:event",
                routes=(wire.RouteRef(route_id="route", route_revision=1),),
                event_id=RESULT,
                ledger_seq=1,
            ),
        )
        receipt = await inbox.deliver(request)
        assert receipt.status is wire.DeliveryStatus.RECEIVED
        assert isinstance(request.payload, wire.EventInputPayload)
        assert receipt.delivery_key == request.payload.delivery_key
        assert len(execution.inputs) == 1
        duplicate = await inbox.deliver(request)
        assert duplicate.duplicate
        assert len(execution.inputs) == 1
        assert not execution.starts

    asyncio.run(run())


def test_inflight_conflict_and_cancelled_waiter_do_not_block_other_tasks(tmp_path: Path) -> None:
    async def run() -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        execution = FakeExecution()

        async def report(result: TaskControlResult) -> None:
            pass

        proxy = MissionProxy(TaskManager(execution, report=report))

        async def snapshot(message: wire.CoreToMission) -> TaskSnapshot:
            current = _snapshot(execution=wire.ExecutionCondition.STARTING)
            return replace(
                project_snapshot(
                    current,
                    binding_owner_epoch=1,
                    retained_attempts=(),
                    pending_start_control_id="control",
                ),
                task_id=message.task_id,
            )

        async def envelope(message: wire.CoreToMission) -> DispatchEnvelope:
            entered.set()
            await release.wait()
            return _envelope(tmp_path)

        async def content(message: wire.CoreToMission) -> str:
            raise AssertionError("not an input")

        inbox = MissionProtocolInbox(proxy, snapshot=snapshot, envelope=envelope, content=content)
        request = _control()
        first = asyncio.create_task(inbox.deliver(request))
        await asyncio.wait_for(entered.wait(), timeout=1)
        conflict = request.model_copy(
            update={"payload": request.payload.model_copy(update={"reason": "changed"})}
        )
        receipt = await inbox.deliver(conflict)
        assert receipt.error is not None
        assert receipt.error.code is wire.MissionErrorCode.IDEMPOTENCY_CONFLICT
        other = wire.CoreToMission(
            message_id=RESULT,
            space="me",
            task_id=RESULT,
            task_revision=2,
            owner_epoch=1,
            occurred_at=NOW,
            type="task.snapshot",
            payload=wire.TaskSnapshotPayload(
                snapshot=_snapshot().model_copy(update={"task_id": RESULT})
            ),
        )
        assert (
            await asyncio.wait_for(inbox.deliver(other), timeout=1)
        ).status is wire.DeliveryStatus.RECEIVED
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert (await inbox.deliver(request)).status is wire.DeliveryStatus.RECEIVED
        await proxy.drain()
        assert len(execution.starts) == 1

    asyncio.run(run())
