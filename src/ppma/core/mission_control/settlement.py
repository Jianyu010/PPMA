"""Settle a reviewed execution without treating a transport receipt as task completion."""

from datetime import datetime

from ppma.common import mission_protocol as wire
from ppma.core.mission_control import keys
from ppma.core.mission_control.backlog import return_backlog
from ppma.core.mission_control.lifecycle import LifecycleAction, next_step
from ppma.core.mission_control.locks import execution_ended
from ppma.core.mission_control.models import (
    MissionAttempt,
    MissionReceipt,
    MissionRecord,
    MissionRoute,
    MissionScope,
    MissionTask,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.storage.ports.read import StateReader
from ppma_contracts.ids import new_ulid


async def settle_result(
    state: StateReader,
    space: str,
    task: MissionTask,
    attempt_id: str,
    message_id: str | None,
    *,
    now: datetime,
) -> MissionCommit | None:
    """Called only after the existing dispatch review has committed its terminal record."""
    key = "staged_mission_results/" + attempt_id
    staged = await state.get(space, key)
    if staged is None or staged.value.get("reviewed"):
        return None
    from ppma.core.mission_control.operations import RESULT_ADAPTER

    result = RESULT_ADAPTER.validate_python(staged.value["result"])
    dispatch = await state.get(space, "dispatches/" + result.dispatch_id)
    if dispatch is None or dispatch.value.get("status") not in ("completed", "failed", "cancelled"):
        raise ValueError("mission result has not completed Core review")
    found = await state.get(space, keys.attempt_key(attempt_id))
    if found is None:
        raise ValueError("reviewed attempt is missing")
    attempt = MissionAttempt.model_validate(found.value)
    if attempt.task_id != task.task_id or attempt.dispatch_id != result.dispatch_id:
        raise ValueError("reviewed result belongs to another execution")
    changed: list[MissionRecord] = []
    deletes: tuple[str, ...] = ()
    terminalized = False
    task_advanced = False
    # The reviewed dispatch is terminal, so this execution ended with the condition the review
    # settles it in: ``stopped`` for a deliverable, ``failed`` for a failure. The task, its
    # binding and the attempt record all carry it, or consistency reports the settlement's own
    # task as a binding/attempt disagreement (#1519 F2).
    ended = wire.ExecutionCondition.STOPPED
    if (
        task.binding is not None
        and task.binding.attempt_id == attempt_id
        and task.owner_epoch == attempt.owner_epoch
    ):
        # Which pair that leaves is the one lifecycle authority's question, not a second table
        # here (#1519): the completion step records the ended execution — and settles a committed
        # pause — and a cycle that does not keep the task then accepts the reviewed outcome. A
        # pair the step refuses is the owner's to settle: ``paused`` means the pause was already
        # answered, and the reviewed result must not complete a task the owner is holding.
        step = next_step(task.lifecycle, task.execution, LifecycleAction.EXECUTION_COMPLETED)
        continuing = task.watch is not None and task.watch.until > now
        if step.accepted and not continuing and execution_ended(step.execution):
            acceptance = (
                LifecycleAction.DELIVERABLE_ACCEPTED
                if result.outcome.value == "completed"
                else LifecycleAction.FAILURE_ACCEPTED
            )
            accepted = next_step(step.lifecycle, step.execution, acceptance)
            if accepted.accepted:
                step = accepted
        if step.accepted and step.execution is not None and execution_ended(step.execution):
            ended = step.execution
        # A pair the step refuses is not advanced — ``paused`` is the owner's, and a terminal
        # lifecycle stays terminal — but the reviewed dispatch is terminal all the same, so the
        # proof of the ended execution is recorded on the execution column and the binding, the
        # way a status line that proves the end records itself. Writing the attempt alone would
        # leave consistency reading a binding/attempt disagreement on the task the settlement just
        # looked at, and the lock records would go on fencing a resource nobody holds any more
        # (#1519 F7).
        lifecycle = step.lifecycle if step.accepted else task.lifecycle
        execution = step.execution if step.accepted else ended
        releases = step.release_locks if step.accepted else execution_ended(execution)
        terminalized = step.accepted and step.retire_routes
        # The revision is the fence owner controls and decision requests are checked against, so
        # it follows every change the settlement commits — recording the checkpoint and clearing
        # the task's locks are both changes — and not only a moved pair (#1519 F4, F5).
        released = releases and bool(task.resource_locks)
        task_advanced = (
            (step.changed if step.accepted else False) or task.checkpoint_ref != key or released
        )
        changed.append(
            task.model_copy(
                update={
                    "lifecycle": lifecycle,
                    "execution": execution,
                    "task_revision": task.task_revision + int(task_advanced),
                    "binding": task.binding.model_copy(update={"status": execution}),
                    "checkpoint_ref": key,
                    "resource_locks": () if releases else task.resource_locks,
                    "updated_at": now,
                }
            )
        )
        if releases:
            deletes = tuple(
                record.key
                for record in await state.list(space, prefix=keys.LOCKS_PREFIX)
                if record.value.get("task_id") == task.task_id
            )
    changed.insert(
        0,
        attempt.model_copy(
            update={
                "condition": ended,
                "stop_confirmed_at": now,
                "ended_at": now,
            }
        ),
    )
    extra = [
        MissionWrite(key, {**staged.value, "reviewed": True}),
        MissionWrite(
            dispatch.key, {**dispatch.value, "artifacts": staged.value.get("artifacts", [])}
        ),
    ]
    if terminalized:
        pending, wakes = await return_backlog(
            state, space, task.task_id, now=now, wake_id=new_ulid()
        )
        changed.extend(pending)
        extra.extend(wakes)
        for record in await state.list(space, prefix=keys.ROUTES_PREFIX):
            route = MissionRoute.model_validate(record.value)
            if route.task_id == task.task_id and route.delivering:
                changed.append(
                    route.model_copy(
                        update={
                            "state": wire.RouteState.RETIRED,
                            "retired_at": now,
                            "retired_cause": "task accepted as terminal",
                        }
                    )
                )
        for record in await state.list(space, prefix=keys.SCOPES_PREFIX):
            grant = MissionScope.model_validate(record.value)
            if grant.task_id == task.task_id and grant.live:
                changed.append(grant.model_copy(update={"revoked_at": now}))
    if message_id:
        receipt_record = await state.get(
            space, keys.receipt_key("task:" + task.task_id, message_id)
        )
        if receipt_record:
            receipt = MissionReceipt.model_validate(receipt_record.value)
            changed.append(
                receipt.model_copy(
                    update={
                        "receipt": receipt.receipt.model_copy(
                            update={
                                "status": wire.SubmitStatus.COMMITTED,
                                "task_revision": task.task_revision + int(task_advanced),
                                "owner_epoch": task.owner_epoch,
                            }
                        )
                    }
                )
            )
    return MissionCommit(records=tuple(changed), extra=tuple(extra), deletes=deletes)
