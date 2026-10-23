"""End-to-end story: a revoke of an old epoch stops A1 by its control, never by "now" (§21.10).

The story drives the production object graph — ``Runtime`` → ``EpistemicCore`` → ``Committer``
over real in-memory stores — through the revoke order of §21.10: one attempt A1 fenced in epoch 5;
a Core commit that records ``revoked`` at epoch 6 together with the revoke control whose
``target_epoch`` is 5; a Mission that has already read the epoch-6 snapshot and still reports the
result for A1; a grant whose expiry must not block that stop; a per-attempt reconciliation that
must not restore authority; and an unknown outcome that blocks a stand-in instead of starting a
second execution.

Two facts about this checkout are stated rather than imitated. First, nothing in ``src/``
originates a revoke: the only ``MissionControl`` ever constructed is restart recovery's
resume, so no Core decision writes a ``ControlOperation.REVOKE``. ``_on_control`` does apply
one — it is what sets ``TaskLifecycle.REVOKED`` — but only a result that arrives from Missions.
The tests therefore seed that one commit through the real ``Committer``
seam exactly as the missing producer would have written it, and then drive every Mission → Core
message through ``runtime.missions.submit``. Second, ``MissionScope.revoked_at`` has no writer,
so "no authority was revived" is asserted as "the committed scope record is byte-identical
before and after", which is the strongest claim this seam can actually make.

Isolation is deliberately asserted only where it is enforced. ``_on_control`` correlates the
result to a committed control by ``control_message_id`` and refuses an epoch the control does not
own, which is what these tests pin. It applies each ``AttemptDisposition`` by ``attempt_id`` alone,
however: it checks neither that the attempt belongs to the message's own task, nor that the
control's ``target_attempts`` named it, nor that the disposition's ``dispatch_id`` matches the
attempt's. No assertion here claims that enforcement, because the code does not provide it.

The Runtime stamps with the manual clock, so every recorded instant is compared to the exact
instant the revoke was committed and no assertion waits on wall-clock time.
"""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ppma.common.mission_protocol import (
    AttemptDisposition,
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    MatchClause,
    MissionErrorCode,
    MissionMatcher,
    MissionToCore,
    RouteState,
    SnapshotReadStatus,
    SubmitReceipt,
    SubmitStatus,
    TaskLifecycle,
)
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionAttempt,
    MissionControl,
    MissionRecord,
    MissionRoute,
    MissionScope,
    MissionTask,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma_contracts.ids import new_ulid
from tests.runtime import helpers
from tests.runtime.manual_clock import START, ManualClock

SPACE = "me"
AT = START
"""The one instant these tests record: ``ManualClock`` does not move unless a test moves it."""

TASK = new_ulid()
DISPATCH = new_ulid()
ATTEMPT = new_ulid()
CONTROL = new_ulid()
CONTROL_MESSAGE = new_ulid()
SCOPE = "scope-calendar"
ROUTE = "route-calendar"
REVISION = 3
STATUS_SEQUENCE = 41
OLD_EPOCH = 5
"""A1's epoch: the one the revoke names, and the only epoch its result may be judged by."""
NEW_EPOCH = 6
"""The epoch the revoke commits: the task moves on, and A1's execution becomes history."""
STOP_WINDOW = timedelta(seconds=30)

CAPABILITIES = ExecutionCapabilities(inspect=True, stop=True)
MATCHER = MissionMatcher(clauses=(MatchClause(app="calendar", event_type="calendar.event"),))


def _binding(*, status: ExecutionCondition = ExecutionCondition.RUNNING) -> ExecutionBinding:
    """The execution pair A1 was started under, as Missions reported it at epoch 5."""
    return ExecutionBinding(
        dispatch_id=DISPATCH,
        attempt_id=ATTEMPT,
        status=status,
        status_sequence=STATUS_SEQUENCE,
        start_revision=REVISION,
        capabilities=CAPABILITIES,
    )


def _task(*, owner_epoch: int, lifecycle: TaskLifecycle) -> MissionTask:
    """The committed continuing task, at the epoch and lifecycle the step under test needs."""
    return MissionTask(
        task_id=TASK,
        space=SPACE,
        work_key="calendar://primary/2026-10-13",
        worker_key="worker-1",
        partition="calendar/primary",
        task_revision=REVISION,
        owner_epoch=owner_epoch,
        lifecycle=lifecycle,
        execution=ExecutionCondition.RUNNING,
        binding=_binding(),
        capabilities=CAPABILITIES,
        scope_ids=(SCOPE,),
        last_control_id=CONTROL if owner_epoch == NEW_EPOCH else None,
        created_at=AT,
        updated_at=AT,
    )


def _attempt() -> MissionAttempt:
    """A1: fenced, still recorded as running, with no stop confirmation of its own yet."""
    return MissionAttempt(
        attempt_id=ATTEMPT,
        task_id=TASK,
        dispatch_id=DISPATCH,
        owner_epoch=OLD_EPOCH,
        condition=ExecutionCondition.RUNNING,
        status_sequence=STATUS_SEQUENCE,
        start_revision=REVISION,
        capabilities=CAPABILITIES,
        fenced=True,
        created_at=AT,
    )


def _scope(*, expires_at: datetime | None) -> MissionScope:
    """The grant the task may start under; ``expires_at`` is what step 4 of the story varies."""
    return MissionScope(
        scope_id=SCOPE,
        task_id=TASK,
        owner_epoch=OLD_EPOCH,
        matcher=MATCHER,
        granted_decision_id=f"decision:{new_ulid()}",
        expires_at=expires_at,
        created_at=AT,
    )


def _route() -> MissionRoute:
    """The route still delivering for the task when the revoke lands (it must be retired)."""
    return MissionRoute(
        route_id=ROUTE,
        task_id=TASK,
        scope_id=SCOPE,
        owner_epoch=OLD_EPOCH,
        route_revision=REVISION,
        matcher=MATCHER,
        reason="watch the primary calendar",
        about=("about_me",),
        state=RouteState.ACTIVE,
        start_sequence=4,
        installed_at=AT,
        activated_at=AT,
        created_at=AT,
    )


def _fenced(*, expires_at: datetime | None = None) -> tuple[MissionRecord, ...]:
    """Step 1: the committed epoch-5 state — task, A1, the grant and the delivering route."""
    return (
        _task(owner_epoch=OLD_EPOCH, lifecycle=TaskLifecycle.RUNNING),
        _attempt(),
        _scope(expires_at=expires_at),
        _route(),
    )


def _revoke() -> tuple[MissionTask, MissionAttempt, MissionControl]:
    """Step 2: ``revoked`` at epoch 6, committed with the control that names epoch 5 and A1.

    The task's owner moves on at the same instant the fenced intent is recorded, so no later
    message can be judged by "the current epoch": only the control this commit published says
    which attempt the stop is about.
    """
    stopping = _attempt().model_copy(
        update={"stop_requested_at": AT, "stop_deadline_at": AT + STOP_WINDOW}
    )
    control = MissionControl(
        control_id=CONTROL,
        message_id=CONTROL_MESSAGE,
        task_id=TASK,
        operation=ControlOperation.REVOKE,
        request_revision=REVISION,
        current_epoch=NEW_EPOCH,
        target_epoch=OLD_EPOCH,
        target_attempts=(ATTEMPT,),
        commit_ref=f"decision:{new_ulid()}",
        state=ControlState.COMMITTED,
        stop_deadline_at=AT + STOP_WINDOW,
        created_at=AT,
        updated_at=AT,
    )
    return (_task(owner_epoch=NEW_EPOCH, lifecycle=TaskLifecycle.REVOKED), stopping, control)


def _outcome(
    result: ControlResultValue,
    disposition: ControlResultValue,
    *,
    control_message_id: str = CONTROL_MESSAGE,
) -> ControlResultPayload:
    """One task-scoped revoke result: what the control itself did, and what it did to A1."""
    return ControlResultPayload(
        control_message_id=control_message_id,
        result=result,
        handle_ref="handle:a1",
        attempts=(
            AttemptDisposition(dispatch_id=DISPATCH, attempt_id=ATTEMPT, disposition=disposition),
        ),
    )


def _result(payload: ControlResultPayload, *, owner_epoch: int) -> MissionToCore:
    """A task-scoped result carries no execution pair; ``owner_epoch`` is what it claims."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=TASK,
        owner_epoch=owner_epoch,
        task_revision=REVISION,
        occurred_at=AT,
        type=payload.type,
        payload=payload,
    )


async def _seed(built: helpers.Built, *records: MissionRecord) -> None:
    """Commit records through the real ``Committer`` seam, the only way state ever changes."""
    assert built.committer is not None
    await built.committer.commit_mission(
        SPACE, MissionCommit(records=tuple(records)), trigger="test.seed"
    )


async def _record(built: helpers.Built, key: str) -> MissionRecord:
    """One committed mission record, parsed by its own key prefix."""
    record = await built.state.get(SPACE, key)
    assert record is not None, f"no committed record at {key}"
    return parse_mission_record(key, record.value)


async def _task_of(built: helpers.Built) -> MissionTask:
    """The committed task record."""
    found = await _record(built, keys.task_key(TASK))
    assert isinstance(found, MissionTask)
    return found


async def _attempt_of(built: helpers.Built) -> MissionAttempt:
    """A1's committed record."""
    found = await _record(built, keys.attempt_key(ATTEMPT))
    assert isinstance(found, MissionAttempt)
    return found


async def _control_of(built: helpers.Built) -> MissionControl:
    """The committed revoke control."""
    found = await _record(built, keys.control_key(CONTROL))
    assert isinstance(found, MissionControl)
    return found


async def _route_of(built: helpers.Built) -> MissionRoute:
    """The committed route the revoke has to retire."""
    found = await _record(built, keys.route_key(ROUTE))
    assert isinstance(found, MissionRoute)
    return found


async def _scope_of(built: helpers.Built) -> MissionScope:
    """The committed grant, read whole so it can be compared byte for byte."""
    found = await _record(built, keys.scope_key(SCOPE))
    assert isinstance(found, MissionScope)
    return found


async def _keys_of(built: helpers.Built, prefix: str) -> tuple[str, ...]:
    """Every committed key under one mission prefix, for absence assertions."""
    return tuple(record.key for record in await built.state.list(SPACE, prefix=prefix))


async def _submit(built: helpers.Built, message: MissionToCore) -> SubmitReceipt:
    """Hand one message to the Core the way Missions does: through the real bridge and lane."""
    return await built.runtime.missions.submit(message)


@pytest.mark.anyio
async def test_the_epoch_six_revoke_stops_the_epoch_five_attempt_by_its_control(
    tmp_path: Path,
) -> None:
    """Steps 1-3: the committed ``control_message_id`` decides which attempt a result stops.

    The Mission reads the snapshot first and sees epoch 6, so "the current epoch" would point at
    nothing this result could legally touch. The stop is still applied to A1, because the control
    the revoke committed names A1's epoch and attempt; and it is applied to nothing else, because
    the control is the only record the payload is correlated with.
    """
    built = helpers.build_runtime(tmp_path, clock=ManualClock().now)
    await _seed(built, *_fenced())
    await built.runtime.start()
    try:
        await _seed(built, *_revoke())

        read = await built.runtime.missions.get_snapshot(SPACE, TASK)
        assert read.status is SnapshotReadStatus.READY
        assert read.snapshot is not None
        assert read.snapshot.owner_epoch == NEW_EPOCH
        assert read.snapshot.lifecycle is TaskLifecycle.REVOKED
        assert read.snapshot.binding is not None
        assert read.snapshot.binding.attempt_id == ATTEMPT
        stopped = _outcome(ControlResultValue.STOPPED, ControlResultValue.STOPPED)

        # A result claiming an epoch neither the control nor the task owns is refused outright:
        # the fence is the control's target epoch, not the newest one in the space.
        stale = await _submit(built, _result(stopped, owner_epoch=OLD_EPOCH - 1))
        assert stale.status is SubmitStatus.REJECTED
        assert stale.error is not None
        assert stale.error.code is MissionErrorCode.STALE_OWNER
        assert (await _attempt_of(built)).stop_confirmed_at is None

        # A result naming a control that was never committed is refused too: correlation is by the
        # committed message id, so an invented one authorizes nothing at all.
        invented = await _submit(
            built,
            _result(
                _outcome(
                    ControlResultValue.STOPPED,
                    ControlResultValue.STOPPED,
                    control_message_id=new_ulid(),
                ),
                owner_epoch=OLD_EPOCH,
            ),
        )
        assert invented.status is SubmitStatus.REJECTED
        assert invented.error is not None
        assert invented.error.code is MissionErrorCode.REFERENCE_UNAVAILABLE

        before = await built.state.version(SPACE)
        receipt = await _submit(built, _result(stopped, owner_epoch=OLD_EPOCH))

        assert receipt.status is SubmitStatus.COMMITTED
        assert receipt.error is None
        # The receipt describes the committed task, so it reports epoch 6 while the stop it
        # accepted was judged against epoch 5 — the one fact the two numbers are about.
        assert receipt.owner_epoch == NEW_EPOCH
        assert receipt.task_revision == REVISION
        assert await built.state.version(SPACE) == before + 1, "one commit, state and receipt"

        attempt = await _attempt_of(built)
        assert attempt.stop_confirmed_at == AT
        assert attempt.condition is ExecutionCondition.STOPPED
        assert attempt.reconcile_result == ControlResultValue.STOPPED.value
        assert attempt.owner_epoch == OLD_EPOCH, "history keeps its own epoch"
        assert attempt.fenced is True

        control = await _control_of(built)
        assert control.state is ControlState.STOPPED
        assert control.dispositions == stopped.attempts
        assert control.target_epoch == OLD_EPOCH
        assert control.current_epoch == NEW_EPOCH
        assert control.stop_deadline_at is None, "a confirmed stop owes no further window"
        assert control.blocked_reason is None

        assert (await _task_of(built)).lifecycle is TaskLifecycle.REVOKED
        route = await _route_of(built)
        assert route.state is RouteState.RETIRED
        assert route.retired_cause == "revoked"
        assert route.retired_at == AT
        assert await _keys_of(built, keys.OUTBOX_PREFIX) == (), "nothing was authorized to send"
        assert await _keys_of(built, keys.CONTROLS_PREFIX) == (keys.control_key(CONTROL),)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_an_expired_grant_does_not_block_the_stop_and_never_starts_a_new_attempt(
    tmp_path: Path,
) -> None:
    """Steps 4-5: the grant expired an hour ago, and the stop is still confirmed.

    ``expires_at`` governs whether a task may START, so it must not keep a live execution running:
    the confirmation is recorded at the instant it arrives. What the reconciliation gives back is
    history, so the same commit that confirms the stop revives no scope and authorizes no new
    execution — restart recovery finds the task held and commits nothing at all.
    """
    built = helpers.build_runtime(tmp_path, clock=ManualClock().now)
    await _seed(built, *_fenced(expires_at=AT - timedelta(hours=1)))
    await built.runtime.start()
    try:
        await _seed(built, *_revoke())
        expired = await _scope_of(built)
        assert expired.live is True, "expiry is not revocation, so the record is still live"
        assert expired.expires_at is not None
        assert expired.expires_at < AT

        receipt = await _submit(
            built,
            _result(
                _outcome(ControlResultValue.STOPPED, ControlResultValue.STOPPED),
                owner_epoch=OLD_EPOCH,
            ),
        )

        assert receipt.status is SubmitStatus.COMMITTED
        attempt = await _attempt_of(built)
        assert attempt.stop_confirmed_at == AT, "an expired grant cannot delay a confirmation"
        assert attempt.condition is ExecutionCondition.STOPPED
        # No authority came back with the confirmation: the grant is exactly what it was.
        assert (await _scope_of(built)).model_dump() == expired.model_dump()

        before = await built.state.version(SPACE)
        resumption = await built.core.resume_missions(SPACE)

        assert resumption.survey.space == SPACE
        assert resumption.survey.held == (f"{TASK}: scope or grant no longer authorizes a start",)
        assert resumption.survey.resume == ()
        assert resumption.survey.inspect == (), "a confirmed stop needs no inspection"
        assert resumption.survey.owed == ()
        assert resumption.version == before, "nothing to record, so no commit was made"
        assert await built.state.version(SPACE) == before
        assert await _keys_of(built, keys.CONTROLS_PREFIX) == (keys.control_key(CONTROL),)
        assert await _keys_of(built, keys.OUTBOX_PREFIX) == ()
        assert await _keys_of(built, keys.ATTEMPTS_PREFIX) == (keys.attempt_key(ATTEMPT),)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_an_unknown_outcome_blocks_a_stand_in_instead_of_starting_a_second_execution(
    tmp_path: Path,
) -> None:
    """Step 6: the stop is unproven, so a stand-in is held rather than started.

    An ``unknown`` result is not a stop: A1 keeps running, nothing is confirmed, and the control
    says so. Because the end of that execution is unproven and the task is revoked, recovery both
    inspects it and refuses to resume the task, so no second attempt can begin while the first
    one's end is unknown.
    """
    built = helpers.build_runtime(tmp_path, clock=ManualClock().now)
    await _seed(built, *_fenced())
    await built.runtime.start()
    try:
        await _seed(built, *_revoke())
        receipt = await _submit(
            built,
            _result(
                _outcome(ControlResultValue.UNKNOWN, ControlResultValue.UNKNOWN),
                owner_epoch=OLD_EPOCH,
            ),
        )

        assert receipt.status is SubmitStatus.COMMITTED
        attempt = await _attempt_of(built)
        assert attempt.condition is ExecutionCondition.RUNNING, "unknown did not stop anything"
        assert attempt.stop_confirmed_at is None
        assert attempt.reconcile_result == ControlResultValue.UNKNOWN.value
        assert attempt.inspects == 0

        control = await _control_of(built)
        assert control.state is ControlState.UNKNOWN
        assert control.blocked_reason == f"control {CONTROL} ended unknown"
        assert control.stop_deadline_at == AT + STOP_WINDOW, "the window it still owes stays"

        before = await built.state.version(SPACE)
        resumption = await built.core.resume_missions(SPACE)

        assert resumption.survey.inspect == (ATTEMPT,), "an unproven end is inspected at once"
        assert resumption.survey.held == (f"{TASK}: execution not confirmed unable to continue",)
        assert resumption.survey.resume == ()
        assert resumption.version == before
        assert await built.state.version(SPACE) == before
        # Nothing was dispatched to find out: the block is a recorded reason, not a new message.
        assert await _keys_of(built, keys.CONTROLS_PREFIX) == (keys.control_key(CONTROL),)
        assert await _keys_of(built, keys.OUTBOX_PREFIX) == ()
        assert await _keys_of(built, keys.ATTEMPTS_PREFIX) == (keys.attempt_key(ATTEMPT),)
        assert (await _task_of(built)).lifecycle is TaskLifecycle.REVOKED
    finally:
        await built.runtime.stop()
