"""A revoke fences the epoch it targets while committing the one it creates (#1152).

ADR-0044 §6.1 draws the line the producer side has to keep: the control and the publication
intent it commits carry the *fenced* epoch, the task snapshot carries the *new current* epoch.
The two are different values in one commit, so a later result can only ever answer the execution
the revoke actually stopped.
"""

import pytest

from ppma.common import mission_protocol as wire
from ppma.core.commit import Committer
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionControl,
    MissionOutbox,
    MissionRoute,
    MissionScope,
    MissionTask,
    OutboxKind,
)
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.storage.adapters.memory import in_memory_storage
from tests.core.facade.test_mission_recovery import (
    NOW,
    SPACE,
    _attempt,
    _binding,
    _Ids,
    _route,
    _scope,
    _seed,
    _task,
    _uid,
)


@pytest.mark.anyio
async def test_a_bound_revoke_commits_the_new_epoch_and_fences_the_old_one() -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    managed = _task(
        _uid("revoked-execution"),
        lifecycle=wire.TaskLifecycle.RUNNING,
        execution=wire.ExecutionCondition.RUNNING,
        binding=_binding("revoked-execution"),
    ).model_copy(update={"managed": True})
    running = _attempt(
        "revoked-execution", managed.task_id, wire.ExecutionCondition.RUNNING
    ).model_copy(update={"launch_claimed": True})
    scope, route = _scope("scope-1", managed.task_id), _route("route-1", managed.task_id)
    await _seed(state, (managed, running, scope, route))
    operations = MissionOperations(
        Committer(ledger, state, clock=lambda: NOW), state, ledger, ids=_Ids(), clock=lambda: NOW
    )

    before = await state.version(SPACE)
    await operations.handle(
        SPACE,
        MissionOperation(
            kind="mission.revoke",
            task_id=managed.task_id,
            expected_revision=managed.task_revision,
            expected_epoch=managed.owner_epoch,
        ),
    )

    # The owner epoch, the control, the retirement of every route and grant, and the publication
    # intent are one commit: no reader ever sees a revoked task whose intent still names the old
    # epoch, or an intent published by a task that was not revoked (§6.1, ADR-0044).
    assert await state.version(SPACE) == before + 1
    stored_task = await state.get(SPACE, keys.task_key(managed.task_id))
    assert stored_task is not None
    revoked = MissionTask.model_validate(stored_task.value)
    controls = await state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    assert len(controls) == 1
    control = MissionControl.model_validate(controls[0].value)

    # The snapshot moves to the epoch the revoke creates; the control and its intent stay on the
    # epoch the revoke fences, which is the execution they are about.
    assert revoked.owner_epoch == managed.owner_epoch + 1
    assert control.current_epoch == revoked.owner_epoch
    assert control.target_epoch == managed.owner_epoch
    assert control.target_attempts == (running.attempt_id,)
    assert control.state is ControlState.COMMITTED
    assert revoked.last_control_id == control.control_id

    intents = await state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
    assert len(intents) == 1
    intent = MissionOutbox.model_validate(intents[0].value)
    assert intent.kind is OutboxKind.CONTROL
    assert intent.control_id == control.control_id
    # The durable intent is what Host will publish, so it must name the fenced epoch: a request
    # stamped with the new one would ask the wrong execution to stop (§6.1, #1152).
    assert intent.owner_epoch == managed.owner_epoch
    assert intent.body["owner_epoch"] == managed.owner_epoch
    assert intent.body["message_id"] == control.message_id
    assert intent.body["task_revision"] == revoked.task_revision

    # Nothing of the revoked epoch is left delivering or authorizing new work.
    retired = await state.get(SPACE, keys.route_key(route.route_id))
    assert retired is not None
    assert MissionRoute.model_validate(retired.value).retired_cause == "owner revoke"
    grant = await state.get(SPACE, keys.scope_key(scope.scope_id))
    assert grant is not None
    assert MissionScope.model_validate(grant.value).revoked_at is not None
