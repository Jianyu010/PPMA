"""Apply whitelisted specification changes only at a confirmed execution boundary."""

from collections.abc import Callable
from datetime import datetime

from ppma.common import mission_protocol as wire
from ppma.core import records
from ppma.core.mission_control.models import MissionControl, MissionTask
from ppma.core.mission_control.plan import MissionCommit
from ppma.storage.ports.read import StateReader


async def update_specification(
    state: StateReader,
    space: str,
    task: MissionTask,
    spec: wire.TaskSpecUpdate | None,
    *,
    now: datetime,
    ids: Callable[[], str],
) -> MissionCommit:
    """A live engine cannot silently adopt new permissions, deadlines or spending limits."""
    from ppma.core.mission_control.operations import control_intent

    if task.lifecycle is not wire.TaskLifecycle.PAUSED or task.binding is None:
        raise ValueError("update requires a confirmed paused execution")
    binding = task.binding
    if spec is None:
        raise ValueError("update requires a whitelisted specification")
    if spec.engine is not None or spec.model is not None:
        raise ValueError("this execution backend does not support per-task engine/model updates")
    if spec.work_key is not None and spec.work_key != task.work_key:
        raise ValueError("changing work identity requires a new Core task")
    dispatch = await state.get(space, records.dispatch_key(binding.dispatch_id))
    request = records.dispatch_request(dispatch.value) if dispatch else None
    if request is None:
        raise ValueError("approved dispatch specification is unavailable")
    permitted = (
        task.next_spec.tool_scope
        if task.next_spec and task.next_spec.tool_scope is not None
        else request.tool_scope
    )
    if spec.tool_scope is not None and not set(spec.tool_scope) <= set(permitted):
        raise ValueError("update cannot widen the Core-approved tool scope")
    if spec.deadline_at is not None and spec.deadline_at <= now:
        raise ValueError("updated deadline already expired")
    previous = task.next_spec or wire.TaskSpecUpdate()
    merged = previous.model_copy(update=spec.model_dump(exclude_none=True))
    control_id = ids()
    task = task.model_copy(
        update={
            "next_spec": merged,
            "task_revision": task.task_revision + 1,
            "last_control_id": control_id,
            "updated_at": now,
            "deadline_at": merged.deadline_at or task.deadline_at,
            "budget_usd": merged.budget_usd if merged.budget_usd is not None else task.budget_usd,
        }
    )
    control = MissionControl(
        control_id=control_id,
        message_id=ids(),
        task_id=task.task_id,
        operation=wire.ControlOperation.UPDATE,
        request_revision=task.task_revision,
        current_epoch=task.owner_epoch,
        target_epoch=task.owner_epoch,
        dispatch_id=binding.dispatch_id,
        attempt_id=binding.attempt_id,
        target_attempts=(binding.attempt_id,),
        spec=merged,
        commit_ref="mission.update:" + control_id,
        created_at=now,
        updated_at=now,
    )
    return MissionCommit(records=(task, control), intents=(control_intent(control, task, now),))
