"""Owner controls remain lawful before a task has an execution binding (PR #1477 F8)."""

from typing import Any

import pytest

from ppma.common import mission_protocol as wire
from ppma.core.commit import Committer
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    ControlState,
    InputDisposition,
    MissionControl,
    MissionInput,
    MissionOutbox,
    MissionResourceLock,
    MissionTask,
)
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.storage.adapters.memory import in_memory_storage
from tests.core.facade.test_mission_recovery import (
    NOW,
    SPACE,
    _attempt,
    _Ids,
    _route,
    _scope,
    _seed,
    _task,
    _uid,
)


@pytest.mark.anyio
async def test_owner_control_survives_concurrent_result_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    task = _task(_uid("contended-owner-control"))
    await _seed(state, (task,))
    committer = Committer(ledger, state, clock=lambda: NOW)
    operations = MissionOperations(committer, state, ledger, ids=_Ids(), clock=lambda: NOW)
    original = committer.commit_mission
    competing = 0

    async def concurrent(space: str, plan: MissionCommit, **kwargs: Any) -> Any:
        nonlocal competing
        if competing < 4:
            competing += 1
            await original(
                space,
                MissionCommit(extra=(MissionWrite("result-progress", {"step": competing}),)),
                trigger="test.concurrent-review",
            )
        return await original(space, plan, **kwargs)

    monkeypatch.setattr(committer, "commit_mission", concurrent)
    await operations.handle(
        SPACE,
        MissionOperation(
            kind="mission.pause",
            task_id=task.task_id,
            expected_revision=task.task_revision,
            expected_epoch=task.owner_epoch,
        ),
    )
    controls = await state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    assert len(controls) == 1, "failed CAS plans must not duplicate the owner control"
    stored = await state.get(SPACE, keys.task_key(task.task_id))
    assert stored is not None
    assert stored.value["lifecycle"] == "paused"
    assert stored.value["task_revision"] == task.task_revision + 1


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["pause", "revoke"])
async def test_owner_controls_an_unbound_ready_task_in_one_core_commit(operation: str) -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    task = _task(_uid("never-started"), resource_locks=(keys.UNKNOWN_RESOURCE,))
    scope, route = _scope("scope-1", task.task_id), _route("route-1", task.task_id)
    pending = MissionInput(
        task_id=task.task_id,
        event_id="event-1",
        ledger_seq=1,
        registered_at=NOW,
        updated_at=NOW,
    )
    held = MissionResourceLock(
        canonical_key=keys.UNKNOWN_RESOURCE,
        task_id=task.task_id,
        owner_epoch=task.owner_epoch,
        acquired_at=NOW,
    )
    await _seed(state, (task, scope, route, pending, held))
    operations = MissionOperations(
        Committer(ledger, state, clock=lambda: NOW), state, ledger, ids=_Ids(), clock=lambda: NOW
    )
    before = await state.version(SPACE)
    result = await operations.handle(
        SPACE,
        MissionOperation(
            kind="mission." + operation,
            task_id=task.task_id,
            expected_revision=task.task_revision,
            expected_epoch=task.owner_epoch,
        ),
    )
    stored = await state.get(SPACE, keys.task_key(task.task_id))
    assert stored is not None
    assert stored.provenance.trigger == "mission." + operation
    updated = MissionTask.model_validate(stored.value)
    assert updated.lifecycle.value == ("paused" if operation == "pause" else "revoked")
    assert updated.execution is wire.ExecutionCondition.STOPPED
    assert updated.binding is None
    assert updated.owner_epoch == task.owner_epoch + (operation == "revoke")
    assert updated.task_revision == task.task_revision + 1
    assert await state.version(SPACE) == before + 1
    assert not result.mission_work
    assert await state.list(SPACE, prefix=keys.ATTEMPTS_PREFIX) == []
    assert await state.list(SPACE, prefix=keys.OUTBOX_PREFIX) == []
    assert await state.get(SPACE, keys.lock_key(held.canonical_key)) is None
    controls = await state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    assert len(controls) == 1
    control = MissionControl.model_validate(controls[0].value)
    assert control.state is ControlState.STOPPED
    assert control.attempt_id is control.dispatch_id is None
    assert control.target_attempts == ()
    assert updated.last_control_id == control.control_id
    old_input = await state.get(SPACE, keys.input_record_key(task.task_id, "event-1", "event"))
    assert old_input is not None
    disposition = MissionInput.model_validate(old_input.value).disposition
    if operation == "revoke":
        assert disposition is InputDisposition.DISPOSED
        grant = await state.get(SPACE, keys.scope_key(scope.scope_id))
        installed = await state.get(SPACE, keys.route_key(route.route_id))
        assert grant is not None
        assert grant.value["revoked_at"] is not None
        assert installed is not None
        assert installed.value["state"] == "retired"
        assert len(await state.list(SPACE, prefix="surface/wake/")) == 1
    else:
        assert disposition is InputDisposition.NONE
    version = await state.version(SPACE)
    await operations.handle(
        SPACE,
        MissionOperation(
            kind="mission." + operation,
            task_id=task.task_id,
            expected_revision=updated.task_revision,
            expected_epoch=updated.owner_epoch,
        ),
    )
    assert await state.version(SPACE) == version


@pytest.mark.anyio
async def test_unbound_unknown_execution_cannot_be_paused_as_confirmed_stopped() -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    task = _task(_uid("unknown"), execution=wire.ExecutionCondition.UNKNOWN)
    await _seed(state, (task,))
    operations = MissionOperations(
        Committer(ledger, state, clock=lambda: NOW), state, ledger, ids=_Ids(), clock=lambda: NOW
    )
    version = await state.version(SPACE)
    with pytest.raises(ValueError, match="execution"):
        await operations.handle(SPACE, MissionOperation(kind="mission.pause", task_id=task.task_id))
    assert await state.version(SPACE) == version


@pytest.mark.anyio
async def test_repeated_pause_of_a_pausing_task_mints_no_new_control() -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    task = _task(_uid("pausing"), lifecycle=wire.TaskLifecycle.PAUSING)
    await _seed(state, (task,))
    operations = MissionOperations(
        Committer(ledger, state, clock=lambda: NOW), state, ledger, ids=_Ids(), clock=lambda: NOW
    )
    version = await state.version(SPACE)
    await operations.handle(SPACE, MissionOperation(kind="mission.pause", task_id=task.task_id))
    assert await state.version(SPACE) == version
    assert await state.list(SPACE, prefix=keys.CONTROLS_PREFIX) == []


@pytest.mark.anyio
@pytest.mark.parametrize("retained_attempt", [False, True])
async def test_unbound_revoke_does_not_release_unconfirmed_execution_locks(
    retained_attempt: bool,
) -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    task = _task(
        _uid("unreconciled"),
        execution=wire.ExecutionCondition.STOPPED
        if retained_attempt
        else wire.ExecutionCondition.UNKNOWN,
        resource_locks=(keys.UNKNOWN_RESOURCE,),
    )
    held = MissionResourceLock(
        canonical_key=keys.UNKNOWN_RESOURCE,
        task_id=task.task_id,
        owner_epoch=task.owner_epoch,
        acquired_at=NOW,
    )
    attempts = (
        (_attempt("older", task.task_id, wire.ExecutionCondition.UNKNOWN),)
        if retained_attempt
        else ()
    )
    await _seed(state, (task, held, *attempts))
    operations = MissionOperations(
        Committer(ledger, state, clock=lambda: NOW), state, ledger, ids=_Ids(), clock=lambda: NOW
    )
    await operations.handle(SPACE, MissionOperation(kind="mission.revoke", task_id=task.task_id))
    stored = await state.get(SPACE, keys.task_key(task.task_id))
    assert stored is not None
    updated = MissionTask.model_validate(stored.value)
    assert updated.lifecycle is wire.TaskLifecycle.REVOKED
    assert updated.owner_epoch == task.owner_epoch + 1
    assert await state.get(SPACE, keys.lock_key(held.canonical_key)) is not None
    outbox = await state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
    assert len(outbox) == 1
    intent = MissionOutbox.model_validate(outbox[0].value)
    message = wire.CoreToMission.model_validate(intent.body)
    assert message.owner_epoch == task.owner_epoch
    assert message.dispatch_id is message.attempt_id is None
    controls = await state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    control = MissionControl.model_validate(controls[0].value)
    assert control.state is ControlState.COMMITTED
    assert control.target_attempts == tuple(attempt.attempt_id for attempt in attempts)
