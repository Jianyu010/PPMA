"""PR #1477 recovery controls cross the real inbox and respect released revoke locks."""

from pathlib import Path

import pytest

from ppma.common import mission_protocol as wire
from ppma.core.facade.mission_messages import MissionMessages
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionResourceLock
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope
from ppma.missions.inbox import MissionProtocolInbox
from ppma.missions.protocol import project_snapshot
from ppma.missions.proxy import MissionProxy
from ppma.missions.task_manager import TaskControlResult, TaskManager, TaskSnapshot
from tests.core.facade.test_mission_recovery import (
    NOW,
    SPACE,
    _attempt,
    _binding,
    _harness,
    _Ids,
    _resumable,
    _task,
)
from tests.missions.test_task_manager import FakeExecution


@pytest.mark.anyio
@pytest.mark.parametrize("lifecycle", [wire.TaskLifecycle.READY, wire.TaskLifecycle.PAUSED])
async def test_recovered_start_and_resume_reach_real_inbox(
    tmp_path: Path, lifecycle: wire.TaskLifecycle
) -> None:
    task = _resumable("recover-inbox", lifecycle=lifecycle)
    recovery, state, seam = await _harness(task)
    await recovery.resume(SPACE)
    intent = seam.plans[0].intents[0]
    message = wire.CoreToMission.model_validate(intent.body)
    assert isinstance(message.payload, wire.TaskControlPayload)
    reader = MissionMessages(seam, state, ids=_Ids(), clock=lambda: NOW)

    async def snapshot(delivery: wire.CoreToMission) -> TaskSnapshot:
        current = (await reader.get_snapshot(SPACE, delivery.task_id)).snapshot
        assert current is not None
        assert isinstance(delivery.payload, wire.TaskControlPayload)
        return project_snapshot(
            current,
            binding_owner_epoch=current.binding_owner_epoch,
            retained_attempts=(),
            pending_start_control_id=delivery.payload.control_id,
        )

    async def envelope(delivery: wire.CoreToMission) -> DispatchEnvelope:
        assert delivery.dispatch_id is not None
        return DispatchEnvelope(
            dispatch_id=delivery.dispatch_id,
            goal="resume the committed work",
            completion_criteria=(),
            context=(),
            tool_scope=(),
            budget=Budget(max_wall_seconds=10),
            deadline=None,
            stop_conditions=(),
            workspace=tmp_path,
        )

    async def content(delivery: wire.CoreToMission) -> str:
        raise AssertionError("a control does not resolve event content")

    results: list[TaskControlResult] = []

    async def report(result: TaskControlResult) -> None:
        results.append(result)

    execution = FakeExecution()
    proxy = MissionProxy(TaskManager(execution, report=report))
    inbox = MissionProtocolInbox(proxy, snapshot=snapshot, envelope=envelope, content=content)
    receipt = await inbox.deliver(message)
    assert receipt.status is wire.DeliveryStatus.RECEIVED, receipt.error
    await proxy.drain()
    assert len(execution.starts) == 1
    assert results[0].kind.value == "applied"
    assert (await inbox.deliver(message)).status is wire.DeliveryStatus.RECEIVED
    await proxy.drain()
    assert len(execution.starts) == 1


@pytest.mark.anyio
async def test_confirmed_revoked_task_does_not_hold_a_phantom_lock() -> None:
    revoked = _task(
        "revoked",
        lifecycle=wire.TaskLifecycle.REVOKED,
        binding=_binding("ended", status=wire.ExecutionCondition.STOPPED),
        resource_locks=(keys.UNKNOWN_RESOURCE,),
    )
    pending = _resumable("next-task", resource_locks=(keys.UNKNOWN_RESOURCE,))
    ended = _attempt(
        "ended", revoked.task_id, wire.ExecutionCondition.STOPPED, stop_confirmed_at=NOW
    )
    recovery, _state, _seam = await _harness(revoked, ended, pending)
    survey = await recovery.survey(SPACE)
    assert pending.task_id in survey.resume
    assert not any(reason.startswith(pending.task_id + ":") for reason in survey.held)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "condition", [wire.ExecutionCondition.UNKNOWN, wire.ExecutionCondition.RUNNING]
)
async def test_revoked_unconfirmed_execution_still_blocks_replacement(
    condition: wire.ExecutionCondition,
) -> None:
    revoked = _task(
        "revoked",
        lifecycle=wire.TaskLifecycle.REVOKED,
        execution=condition,
        binding=_binding("old", status=condition),
        resource_locks=(keys.UNKNOWN_RESOURCE,),
    )
    pending = _resumable("next-task", resource_locks=(keys.UNKNOWN_RESOURCE,))
    recovery, _state, _seam = await _harness(
        revoked, _attempt("old", revoked.task_id, condition), pending
    )
    survey = await recovery.survey(SPACE)
    assert pending.task_id not in survey.resume
    assert f"{pending.task_id}: a resource lock is held by another live task" in survey.held


@pytest.mark.anyio
async def test_retained_unknown_attempt_blocks_even_if_revoked_current_binding_stopped() -> None:
    revoked = _task(
        "revoked",
        lifecycle=wire.TaskLifecycle.REVOKED,
        binding=_binding("ended", status=wire.ExecutionCondition.STOPPED),
        resource_locks=(keys.UNKNOWN_RESOURCE,),
    )
    pending = _resumable("next-task", resource_locks=(keys.UNKNOWN_RESOURCE,))
    recovery, _state, _seam = await _harness(
        revoked, _attempt("older", revoked.task_id, wire.ExecutionCondition.UNKNOWN), pending
    )
    survey = await recovery.survey(SPACE)
    assert pending.task_id not in survey.resume


@pytest.mark.anyio
async def test_committed_lock_still_blocks_a_terminal_tasks_planned_release() -> None:
    pending = _resumable("next-task", resource_locks=(keys.UNKNOWN_RESOURCE,))
    revoked = _task("revoked", lifecycle=wire.TaskLifecycle.REVOKED)
    lock = MissionResourceLock(
        canonical_key=keys.UNKNOWN_RESOURCE,
        task_id=revoked.task_id,
        owner_epoch=revoked.owner_epoch,
        acquired_at=NOW,
    )
    recovery, _state, _seam = await _harness(revoked, pending, lock)
    survey = await recovery.survey(SPACE)
    assert pending.task_id not in survey.resume
