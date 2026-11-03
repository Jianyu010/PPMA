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
from ppma.hyper_agent.ports.harness import DispatchOutcome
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
    # The reviewed dispatch is terminal, so the execution it settles ends in the condition the
    # review itself proves: a failure — or a budget or timeout end — is a failure, a cancelled run
    # is the stop it was, and a completed deliverable ends the execution it settled (#1519 F11).
    # An end the record already proved is never overwritten, either way: a stop the host confirmed
    # stays the stop the Host still reconciles it by, and a `failed` execution keeps its failure
    # beside a deliverable. The task, its binding and the attempt record then all carry it, or
    # consistency reports the settlement's own task as a binding/attempt disagreement (#1519 F2).
    reviewed = (
        wire.ExecutionCondition.STOPPED
        if result.outcome in (DispatchOutcome.COMPLETED, DispatchOutcome.STOPPED)
        else wire.ExecutionCondition.FAILED
    )
    ended = task.execution if execution_ended(task.execution) else reviewed
    binding = task.binding
    same_epoch = task.owner_epoch == attempt.owner_epoch
    bound = same_epoch and binding is not None and binding.attempt_id == attempt_id
    if bound:
        # Which lifecycle that leaves is the one lifecycle authority's question, not a second
        # table here (#1519): the completion step settles a committed pause, and a cycle that does
        # not keep the task then accepts the reviewed outcome. The execution condition is not the
        # step's to choose (#1519 F13): a completion step always reports ``stopped`` and an
        # accepted failure always ``failed``, so letting either decide would relabel the end the
        # record already proves — a watch cycle that failed read as a clean stop, a confirmed stop
        # rewritten as a failure, and a cancelled run, whose disposition is a failure but whose
        # evidence is a stop. ``ended`` above is the record's own proof or the review's.
        step = next_step(task.lifecycle, task.execution, LifecycleAction.EXECUTION_COMPLETED)
        continuing = task.watch is not None and task.watch.until > now
        if step.accepted and not continuing and execution_ended(step.execution):
            acceptance = (
                LifecycleAction.DELIVERABLE_ACCEPTED
                if result.outcome is DispatchOutcome.COMPLETED
                else LifecycleAction.FAILURE_ACCEPTED
            )
            accepted = next_step(step.lifecycle, step.execution, acceptance)
            if accepted.accepted:
                step = accepted
        # A pair the step refuses is not advanced — ``paused`` means the pause was already
        # answered, and the reviewed result must not complete a task the owner is holding — but
        # the review still proves the execution is over, and that proof is one fact the execution
        # column, the binding and the attempt share (an attempt written alone reads as a
        # binding/attempt disagreement, #1519 F7; a live attempt beside a dispatch the review made
        # final is the hold consistency reports, #1519 F8). It is recorded the way a status line
        # that proves the same end records itself, and at the same revision: the owner's
        # lifecycle, checkpoint and lock stay theirs, so bumping the fence their next control is
        # planned against would turn the resume following a pause into ``task revision changed``.
        released = False
        releases = False
        moved = False
        if step.accepted:
            releases = step.release_locks
            terminalized = step.retire_routes
            # The revision is the fence owner controls and decision requests are checked against,
            # so it follows every change the settlement commits — recording the checkpoint and
            # clearing the task's locks are both changes — and not only a moved pair (#1519 F4,
            # F5).
            released = releases and bool(task.resource_locks)
            task_advanced = step.changed or task.checkpoint_ref != key or released
            moved = True
        if binding is not None:
            changed.append(
                task.model_copy(
                    update={
                        "lifecycle": step.lifecycle if moved else task.lifecycle,
                        "execution": ended,
                        "task_revision": task.task_revision + int(task_advanced),
                        "binding": binding.model_copy(update={"status": ended}),
                        "checkpoint_ref": key if moved else task.checkpoint_ref,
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
    if same_epoch and not attempt.fenced:
        # The reviewed execution's own record ends whether or not the task still binds it: a
        # resume can allocate the next attempt between the review's commit and this settlement,
        # and a final dispatch beside an attempt that may still be live is the hold consistency
        # reports on the task the resume just started (#1519 F12). A fenced attempt is an older
        # epoch's evidence, which ADR-0044 keeps exactly as it was found. An unbound attempt also
        # cannot take ``ended``: that is the pair of whichever execution the task runs now, so the
        # attempt keeps the end its own record proves, else the one its review proves (#1519 F14).
        attempt_end = (
            ended
            if bound
            else attempt.condition
            if execution_ended(attempt.condition)
            else reviewed
        )
        changed.insert(
            0,
            attempt.model_copy(
                update={
                    "condition": attempt_end,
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
