"""Translate the shared mission protocol at the Missions boundary.

Host supplies authorized snapshots, execution envelopes and resolved input references. These
functions never discover authority from an ID, read storage, or import Core/Runtime.
"""

from datetime import datetime

from ppma.common import mission_protocol as wire
from ppma.hyper_agent.ports.harness import DispatchEnvelope
from ppma.missions.task_manager import (
    AttemptReference,
    ControlOperation,
    ControlResultKind,
    ExecutionBinding,
    TaskControl,
    TaskControlResult,
    TaskInput,
    TaskLifecycle,
    TaskSnapshot,
)


def project_snapshot(
    snapshot: wire.TaskSnapshot,
    *,
    retained_attempts: tuple[AttemptReference, ...],
    binding_owner_epoch: int | None,
    pending_start_control_id: str | None = None,
) -> TaskSnapshot:
    """Project a Host-authorized view, requiring explicit historical execution evidence.

    v0.1's current binding has no owner epoch; after revoke it must not inherit the task's new
    epoch. Host must resolve its original epoch and all retained attempts from committed records.
    """
    binding = snapshot.binding
    if (binding is None) != (binding_owner_epoch is None):
        raise ValueError("binding and its original owner epoch must be supplied together")
    if pending_start_control_id is not None and (
        snapshot.execution is not wire.ExecutionCondition.STARTING
        or binding is None
        or binding.status is not wire.ExecutionCondition.STARTING
        or snapshot.last_control_id != pending_start_control_id
    ):
        raise ValueError("pending start requires the matching committed starting intent")
    return TaskSnapshot(
        space=snapshot.space,
        task_id=snapshot.task_id,
        task_revision=snapshot.task_revision,
        owner_epoch=snapshot.owner_epoch,
        lifecycle=TaskLifecycle(snapshot.lifecycle.value),
        dispatch_id=binding.dispatch_id if binding else None,
        attempt_id=binding.attempt_id if binding else None,
        # last_control_id records a committed intent, not successful local execution.
        last_applied_control_id=None,
        can_inject=binding.capabilities.inject if binding else False,
        attempt_owner_epoch=binding_owner_epoch,
        retained_attempts=retained_attempts,
        pending_start_control_id=pending_start_control_id,
    )


def project_control(
    message: wire.CoreToMission, *, envelope: DispatchEnvelope | None = None
) -> TaskControl:
    """Decode an already verified committed intent; a start needs an authorized envelope."""
    payload = message.payload
    if not isinstance(payload, wire.TaskControlPayload):
        raise ValueError("expected task.control")
    if payload.operation is wire.ControlOperation.UPDATE:
        raise wire.MissionProtocolError(
            wire.MissionErrorCode.CAPABILITY_UNSUPPORTED,
            "running execution specification updates are not supported",
        )
    starting = payload.operation in (wire.ControlOperation.START, wire.ControlOperation.RESUME)
    if starting:
        if envelope is None or envelope.dispatch_id != message.dispatch_id:
            raise ValueError("start/resume requires the authorized envelope for its dispatch")
        if message.dispatch_id is None or message.attempt_id is None:
            raise ValueError("start/resume requires its dispatch/attempt pair")
        binding = ExecutionBinding(envelope, message.dispatch_id, message.attempt_id)
    else:
        if envelope is not None:
            raise ValueError("only start/resume accepts an execution envelope")
        binding = None
    return TaskControl(
        control_id=payload.control_id,
        operation=ControlOperation(payload.operation.value),
        space=message.space,
        task_id=message.task_id,
        task_revision=message.task_revision,
        owner_epoch=message.owner_epoch,
        binding=binding,
        target_dispatch_id=None if starting else message.dispatch_id,
        target_attempt_id=None if starting else message.attempt_id,
        commit_ref=payload.commit_ref,
    )


def project_input(message: wire.CoreToMission, *, content_ref: str) -> TaskInput:
    """Preserve event identity and assignment; Host resolves content without dropping labels."""
    payload = message.payload
    if not isinstance(payload, wire.EventInputPayload):
        raise ValueError("expected event.input")
    return TaskInput(
        task_id=message.task_id,
        owner_epoch=message.owner_epoch,
        event_id=payload.event_id,
        ledger_sequence=payload.ledger_seq,
        input_kind=payload.input_kind,
        content_ref=content_ref,
        dispatch_id=message.dispatch_id,
        attempt_id=message.attempt_id,
    )


def control_result_message(
    request: wire.CoreToMission,
    result: TaskControlResult,
    *,
    message_id: str,
    occurred_at: datetime,
) -> wire.MissionToCore:
    """Encode a correlated proposal; persist/retry the returned envelope unchanged at Host.

    v0.1 cannot encode an empty task-scoped revoke result. Raise explicitly instead of inventing
    an attempt or claiming a stop; the Host must retain the control as unconfirmed in this case.
    """
    payload = request.payload
    if not isinstance(payload, wire.TaskControlPayload):
        raise ValueError("expected task.control")
    if (result.control_id, result.task_id, result.owner_epoch) != (
        payload.control_id,
        request.task_id,
        request.owner_epoch,
    ):
        raise ValueError("control result does not belong to its request")
    revoke = payload.operation is wire.ControlOperation.REVOKE
    if revoke and not result.attempt_dispositions:
        raise wire.MissionProtocolError(
            wire.MissionErrorCode.EXECUTION_UNKNOWN,
            "protocol v0.1 cannot encode revoke without retained attempt evidence",
        )
    if not revoke and result.attempt_dispositions:
        raise ValueError("only revoke carries multiple attempt dispositions")
    if (
        not revoke
        and (result.dispatch_id is not None or result.attempt_id is not None)
        and (
            result.dispatch_id,
            result.attempt_id,
        )
        != (request.dispatch_id, request.attempt_id)
    ):
        raise ValueError("control result names another attempt")
    if not revoke and result.kind is ControlResultKind.STOPPED:
        proof = result.stop_confirmation
        if (
            proof is None
            or not proof.confirmed
            or (proof.request.control_id, proof.request.dispatch_id, proof.request.attempt_id)
            != (payload.control_id, request.dispatch_id, request.attempt_id)
        ):
            raise ValueError("stopped result needs confirmation of the requested attempt")
    dispositions = []
    for item in result.attempt_dispositions:
        if item.owner_epoch != request.owner_epoch or (
            item.confirmation.request.control_id,
            item.confirmation.request.dispatch_id,
            item.confirmation.request.attempt_id,
        ) != (payload.control_id, item.dispatch_id, item.attempt_id):
            raise ValueError("revoke disposition does not belong to its fenced attempt")
        confirmation = item.confirmation
        value = wire.ControlResultValue.UNKNOWN
        if confirmation.confirmed:
            value = wire.ControlResultValue.STOPPED
        elif confirmation.reason == "stop unsupported":
            value = wire.ControlResultValue.UNSUPPORTED
        elif confirmation.reason == "stop failed":
            value = wire.ControlResultValue.FAILED
        dispositions.append(
            wire.AttemptDisposition(
                dispatch_id=item.dispatch_id, attempt_id=item.attempt_id, disposition=value
            )
        )
    value = (
        wire.ControlResultValue.UNKNOWN
        if result.kind is ControlResultKind.STALE
        else wire.ControlResultValue(result.kind.value)
    )
    if value is wire.ControlResultValue.STOPPED and any(
        item.disposition is not wire.ControlResultValue.STOPPED for item in dispositions
    ):
        raise ValueError("revoke cannot claim stopped while an attempt is unconfirmed")
    return wire.MissionToCore(
        message_id=message_id,
        space=request.space,
        task_id=request.task_id,
        task_revision=request.task_revision,
        owner_epoch=request.owner_epoch,
        dispatch_id=None if revoke else request.dispatch_id,
        attempt_id=None if revoke else request.attempt_id,
        correlation_id=request.message_id,
        occurred_at=occurred_at,
        type="control.result",
        payload=wire.ControlResultPayload(
            control_message_id=request.message_id, result=value, attempts=tuple(dispositions)
        ),
    )
