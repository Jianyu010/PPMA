"""PR #1477: terminal evidence and current-owner input progress stay fenced."""

import pytest

from ppma.common.mission_protocol import (
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    ExecutionBinding,
    ExecutionCondition,
    ExecutionStatusPayload,
    InputPhase,
    InputProgressPayload,
    TaskLifecycle,
)
from ppma.core.facade.mission_messages import sender_key
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionInput, MissionInputAttempt
from ppma_contracts.ids import new_ulid
from tests.core.facade.test_mission_messages import (
    AT,
    ATTEMPT_ID,
    CONTROL_ID,
    CONTROL_MESSAGE_ID,
    DISPATCH_ID,
    TASK_ID,
    Harness,
    _control,
    _disposition,
    _message,
)


@pytest.mark.anyio
async def test_revoked_task_settles_binding_when_its_stop_is_confirmed() -> None:
    harness = Harness()
    await harness.seed(
        await harness.task(
            lifecycle=TaskLifecycle.REVOKED,
            owner_epoch=1,
            binding=ExecutionBinding(
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                status=ExecutionCondition.RUNNING,
                status_sequence=1,
                start_revision=0,
            ),
        ),
        await harness.attempt(),
        _control(current_epoch=1, target_attempts=(ATTEMPT_ID,)),
    )
    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
    )
    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["lifecycle"] == "revoked"
    assert task["execution"] == task["binding"]["status"] == "stopped"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("ended", "late"),
    [
        (ExecutionCondition.STOPPED, ExecutionCondition.FAILED),
        (ExecutionCondition.FAILED, ExecutionCondition.STOPPED),
    ],
)
async def test_ended_execution_cannot_be_relabelled(
    ended: ExecutionCondition, late: ExecutionCondition
) -> None:
    harness = Harness()
    await harness.seed(
        await harness.task(),
        await harness.attempt(condition=ended, stop_confirmed_at=AT),
    )
    before = await harness.stored(keys.attempt_key(ATTEMPT_ID))
    message = _message(ExecutionStatusPayload(status=late, status_sequence=2))
    await harness.handle(message)
    assert await harness.stored(keys.attempt_key(ATTEMPT_ID)) == before
    receipt = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
    assert receipt["error"]["code"] == "stale_attempt"


@pytest.mark.anyio
@pytest.mark.parametrize("logical", [True, False])
async def test_fenced_owner_cannot_fail_logical_input_or_ack_new_assignment(logical: bool) -> None:
    harness = Harness()
    await harness.seed(await harness.task(owner_epoch=1))
    item: MissionInput | MissionInputAttempt
    if logical:
        item = MissionInput(
            task_id=TASK_ID,
            event_id="event-1",
            ledger_seq=1,
            registered_at=AT,
            updated_at=AT,
        )
        key = keys.input_record_key(TASK_ID, "event-1", "event")
    else:
        item = MissionInputAttempt(
            input_key=keys.input_key("event-1", "event"),
            task_id=TASK_ID,
            binding="new-binding",
            owner_epoch=1,
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            send_message_id=new_ulid(),
            phase=InputPhase.FAILED,
            created_at=AT,
        )
        key = keys.input_attempt_key(item.input_key, item.binding)
    await harness.seed(item)
    before = await harness.stored(key)
    message = _message(
        InputProgressPayload(
            delivery_keys=(key,),
            phase=InputPhase.FAILED if logical else InputPhase.RECEIVED,
        ),
        owner_epoch=0,
    )
    await harness.handle(message)
    assert await harness.stored(key) == before
    receipt = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
    assert receipt["error"]["code"] == "stale_owner"


@pytest.mark.anyio
@pytest.mark.parametrize("bad_result", [None, ControlResultValue.FAILED])
async def test_incomplete_revoke_evidence_does_not_resolve_control(
    bad_result: ControlResultValue | None,
) -> None:
    harness = Harness()
    other = new_ulid()
    await harness.seed(
        await harness.task(),
        await harness.attempt(),
        await harness.attempt(attempt_id=other),
        _control(target_attempts=(ATTEMPT_ID, other)),
    )
    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(
                    _disposition(ATTEMPT_ID),
                    *(() if bad_result is None else (_disposition(other, result=bad_result),)),
                ),
            )
        )
    )
    control = await harness.stored(keys.control_key(CONTROL_ID))
    assert control["state"] == "unknown"
    assert control["blocked_reason"]
    assert (await harness.stored(keys.attempt_key(other)))["condition"] == "running"
    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID), _disposition(other)),
            )
        )
    )
    assert (await harness.stored(keys.control_key(CONTROL_ID)))["state"] == "stopped"


@pytest.mark.anyio
async def test_old_attempt_of_current_owner_cannot_change_logical_input() -> None:
    harness = Harness()
    binding = ExecutionBinding(
        dispatch_id=new_ulid(),
        attempt_id=new_ulid(),
        status=ExecutionCondition.RUNNING,
        status_sequence=1,
        start_revision=1,
    )
    await harness.seed(
        await harness.task(binding=binding),
        MissionInput(
            task_id=TASK_ID, event_id="input", ledger_seq=1, registered_at=AT, updated_at=AT
        ),
    )
    key = keys.input_record_key(TASK_ID, "input", "event")
    before = await harness.stored(key)
    message = _message(InputProgressPayload(delivery_keys=(key,), phase=InputPhase.FAILED))
    await harness.handle(message)
    assert await harness.stored(key) == before
    receipt = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
    assert receipt["error"]["code"] == "stale_attempt"


@pytest.mark.anyio
@pytest.mark.parametrize("phase", [InputPhase.PROCESSING, InputPhase.PROCESSED])
@pytest.mark.parametrize("case", ["pausing", "stopped", "stop_requested"])
async def test_input_progress_cannot_consume_pausing_or_stopped_attempt(
    phase: InputPhase,
    case: str,
) -> None:
    harness = Harness()
    await harness.seed(
        await harness.task(
            lifecycle=TaskLifecycle.PAUSING if case == "pausing" else TaskLifecycle.RUNNING
        ),
        await harness.attempt(
            condition=ExecutionCondition.STOPPED
            if case == "stopped"
            else ExecutionCondition.RUNNING,
            stop_requested_at=AT if case == "stop_requested" else None,
        ),
    )
    item = MissionInputAttempt(
        input_key=keys.input_key("owed-input", "event"),
        task_id=TASK_ID,
        binding="current",
        owner_epoch=0,
        dispatch_id=DISPATCH_ID,
        attempt_id=ATTEMPT_ID,
        send_message_id=new_ulid(),
        created_at=AT,
    )
    await harness.seed(item)
    key = keys.input_attempt_key(item.input_key, item.binding)
    before = await harness.stored(key)
    message = _message(InputProgressPayload(delivery_keys=(key,), phase=phase))
    await harness.handle(message)
    assert await harness.stored(key) == before
    receipt = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
    assert receipt["error"]["code"] == "not_ready"


@pytest.mark.anyio
async def test_pause_control_needs_stop_evidence_for_its_current_pair() -> None:
    harness = Harness()
    await harness.seed(
        await harness.task(lifecycle=TaskLifecycle.PAUSING),
        await harness.attempt(),
        _control(
            operation=ControlOperation.PAUSE,
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
            target_attempts=(ATTEMPT_ID,),
        ),
    )
    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue.FAILED),),
            )
        )
    )
    assert (await harness.stored(keys.control_key(CONTROL_ID)))["state"] == "unknown"
    assert (await harness.stored(keys.task_key(TASK_ID)))["lifecycle"] == "pausing"
