"""Reconcile transport obligations against committed control and input evidence."""

from datetime import datetime, timedelta

from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionControl,
    MissionOutbox,
    OutboxKind,
    OutboxState,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.storage.ports.read import StateReader


async def transport_plan(state: StateReader, space: str, now: datetime) -> MissionCommit | None:
    """A received control is not applied; only a correlated result clears its send intent."""
    changed = []
    for record in await state.list(space, prefix=keys.OUTBOX_PREFIX):
        intent = MissionOutbox.model_validate(record.value)
        if intent.state is not OutboxState.ACKED:
            continue
        status = None
        retry_at = None
        if intent.kind in (OutboxKind.ROUTE_RESULT, OutboxKind.SNAPSHOT):
            status = OutboxState.DONE
        elif intent.kind is OutboxKind.CONTROL and intent.control_id:
            found = await state.get(space, keys.control_key(intent.control_id))
            control = MissionControl.model_validate(found.value) if found else None
            if control and control.state in (ControlState.APPLIED, ControlState.STOPPED):
                status = OutboxState.DONE
            elif control and control.state in (ControlState.UNSUPPORTED, ControlState.FAILED):
                status = OutboxState.BLOCKED
            elif control and control.state is ControlState.UNKNOWN:
                status = (
                    OutboxState.PENDING
                    if control.inspects < inputs.MAX_INSPECTS
                    else OutboxState.BLOCKED
                )
                retry_at = now + timedelta(seconds=inputs.INSPECT_INTERVAL_SECONDS)
            elif control and (now - intent.updated_at).total_seconds() >= 30:
                status = OutboxState.PENDING
                retry_at = now + timedelta(seconds=inputs.INSPECT_INTERVAL_SECONDS)
        elif intent.kind is OutboxKind.EVENT_INPUT:
            assignment = await state.get(space, intent.input_key or "")
            logical = (
                await state.get(
                    space,
                    keys.input_record_key_of(intent.task_id, str(assignment.value["input_key"])),
                )
                if assignment
                else None
            )
            if logical and (
                logical.value.get("disposition") in ("disposed", "rejected")
                or logical.value.get("phase") == "processed"
            ):
                status = OutboxState.DONE
        if status:
            changed.append(
                intent.model_copy(
                    update={"state": status, "next_due_at": retry_at, "updated_at": now}
                )
            )
    return MissionCommit(records=tuple(changed)) if changed else None
