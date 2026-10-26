"""End-to-end story: pause then resume, from a committed ``pausing`` to a superseded old report.

The story follows §21.10's pause/resume order over the production object graph — ``Runtime`` →
``EpistemicCore`` → ``Committer`` over real in-memory stores: a running task gets a committed
pause; while that intent is in flight a receipt and an observation are only what they are; the
task is ``pausing`` until a control result proves the stop; the verified stop releases the old
attempt and writes the task ``paused``; a paused task keeps its pending input for replay; restart
recovery re-reads the space and commits one resume that binds a new attempt; and a late report from
the old attempt cannot clear the current one or take the workspace with it.

Four facts about this checkout are stated rather than imitated, because each one is a place where
the story's step has no producer:

* Nothing commits a pair pause. ``MissionControl`` is only ever written by
  :class:`ppma.core.facade.mission_recovery.MissionRecovery`, and only with ``start``/``resume``;
  the wire format has no Missions → Core type that requests a control at all, so
  ``runtime.missions.submit`` can never commission one. :func:`ppma.core.mission_control.lifecycle.
  next_step` has one caller in ``src/``: ``_on_control`` applies ``stop_confirmed`` to answer a
  committed pause. The tests seed the pause control through the real ``Committer`` seam, exactly as
  the missing producer would have to write it.
* Recovery is the one producer of a start/resume binding, and only for a task a restart finds
  resumable. Nothing else in ``src/`` writes a ``MissionAttempt`` or rebinds ``MissionTask.binding``
  — no wire type asks the Core to start anything — so the second attempt exists only after
  ``resume_missions`` runs; the tests seed one where the story needs a different pair.
* The Core's input handler never consults the task lifecycle, so a Mission's ``processing`` claim
  moves a paused task's input while an acknowledgement cannot move anything at all.
* Workspace cleanup exists but is keyed on dispatch records, not missions: the dispatch runner
  sweeps ULID-named workspaces whose dispatch no record calls in flight, and removes one after its
  dispatch's review is final. No mission message reaches either path, so the last test asserts both
  halves — a workspace made before start is swept, and the one a late report arrives against is
  not.

Every positive assertion is a committed record read back from the store or a stream fact, never a
sleep and never a wall-clock window: the tests read ``datetime.now(UTC)`` through ``_now()`` for
the seeds only, and compare recorded instants to each other.
"""

import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.common.mission_protocol import (
    CORE_TO_MISSION_TYPES,
    MISSION_TO_CORE_TYPES,
    AttemptDisposition,
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    CoreToMission,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    ExecutionStatusPayload,
    InputPhase,
    InputProgressPayload,
    MissionErrorCode,
    MissionProtocolError,
    MissionToCore,
    MissionToCorePayload,
    SubmitReceipt,
    SubmitStatus,
    TaskControlPayload,
    TaskLifecycle,
    parse_mission_message,
    parse_mission_to_core,
)
from ppma.core.commit import MissionCommitted
from ppma.core.mission_control import inputs, keys, lifecycle
from ppma.core.mission_control.lifecycle import LifecycleAction
from ppma.core.mission_control.models import (
    ControlState,
    MissionAttempt,
    MissionControl,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionRecord,
    MissionTask,
    OutboxKind,
    OutboxState,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.survey import MissionResumption
from ppma.missions.sandbox import Sandbox
from ppma_contracts.ids import new_ulid
from tests.runtime import helpers

SPACE = "me"
TASK = new_ulid()
DISPATCH_A1 = new_ulid()
ATTEMPT_A1 = new_ulid()
DISPATCH_A2 = new_ulid()
ATTEMPT_A2 = new_ulid()
CONTROL = new_ulid()
CONTROL_MESSAGE = new_ulid()
EVENT = new_ulid()

REVISION = 1
EPOCH_A1 = 0
"""A1's epoch: the one the pause control fences, and the only epoch a late report may claim."""
EPOCH_A2 = 1
"""A2's epoch: the task moved on, so a message from A1 can never be judged by it."""
STOP_WINDOW = timedelta(seconds=30)

LOGICAL_INPUT = keys.input_key(EVENT, "event")
INPUT_KEY = keys.input_record_key(TASK, EVENT, "event")
BINDING_A1 = keys.binding_key(EPOCH_A1, DISPATCH_A1, ATTEMPT_A1)
DELIVERY_KEY = keys.input_attempt_key(LOGICAL_INPUT, BINDING_A1)


def _now() -> datetime:
    """The one clock the seeds and the Runtime share: aware UTC, read fresh (no fixed instant)."""
    return datetime.now(UTC)


def _binding(
    dispatch_id: str = DISPATCH_A1,
    attempt_id: str = ATTEMPT_A1,
    *,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
    status_sequence: int = 1,
) -> ExecutionBinding:
    """One authorized execution boundary pair, as Missions would have reported it."""
    return ExecutionBinding(
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        status=status,
        status_sequence=status_sequence,
        start_revision=REVISION,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
    )


def _task(
    *,
    lifecycle: TaskLifecycle = TaskLifecycle.RUNNING,
    execution: ExecutionCondition = ExecutionCondition.RUNNING,
    binding: ExecutionBinding | None = None,
    owner_epoch: int = EPOCH_A1,
    checkpoint_ref: str | None = None,
    workspace_ref: str | None = None,
) -> MissionTask:
    """The committed continuing task, at the lifecycle and binding the leg under test needs."""
    when = _now()
    return MissionTask(
        task_id=TASK,
        space=SPACE,
        work_key="thesis://chapter-3",
        worker_key="worker-1",
        partition="thesis/chapter-3",
        task_revision=REVISION,
        owner_epoch=owner_epoch,
        lifecycle=lifecycle,
        execution=execution,
        binding=binding if binding is not None else _binding(),
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        checkpoint_ref=checkpoint_ref,
        workspace_ref=workspace_ref,
        created_at=when,
        updated_at=when,
    )


def _attempt(
    attempt_id: str = ATTEMPT_A1,
    dispatch_id: str = DISPATCH_A1,
    *,
    owner_epoch: int = EPOCH_A1,
    condition: ExecutionCondition = ExecutionCondition.RUNNING,
    status_sequence: int = 1,
    stop_confirmed_at: datetime | None = None,
) -> MissionAttempt:
    """One recorded execution attempt, in the condition the leg under test finds it."""
    return MissionAttempt(
        attempt_id=attempt_id,
        task_id=TASK,
        dispatch_id=dispatch_id,
        owner_epoch=owner_epoch,
        condition=condition,
        status_sequence=status_sequence,
        start_revision=REVISION,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        stop_confirmed_at=stop_confirmed_at,
        created_at=_now(),
    )


def _pause_records(
    task: MissionTask, *, at_lifecycle: TaskLifecycle
) -> tuple[MissionTask, MissionControl, MissionOutbox]:
    """The three records one authorized pause publishes, from the task it moves.

    The lifecycle is passed in rather than assumed, so the test can show it is the one
    ``lifecycle.next_step`` reports and not a value this file invented.
    """
    when = _now()
    control = MissionControl(
        control_id=CONTROL,
        message_id=CONTROL_MESSAGE,
        task_id=TASK,
        operation=ControlOperation.PAUSE,
        request_revision=task.task_revision,
        current_epoch=task.owner_epoch,
        target_epoch=task.owner_epoch,
        dispatch_id=DISPATCH_A1,
        attempt_id=ATTEMPT_A1,
        target_attempts=(ATTEMPT_A1,),
        commit_ref="decision:pause-a1",
        state=ControlState.COMMITTED,
        stop_deadline_at=when + STOP_WINDOW,
        created_at=when,
        updated_at=when,
    )
    paused = task.model_copy(
        update={"lifecycle": at_lifecycle, "last_control_id": CONTROL, "updated_at": when}
    )
    return (paused, control, _pause_intent(control))


def _pause_intent(control: MissionControl) -> MissionOutbox:
    """The durable send intent a pause commits with its control, so a crash re-sends it.

    ``body_hash`` is a placeholder: the intent's own content is not this story's subject, and no
    assertion here reads it.
    """
    return MissionOutbox(
        message_id=control.message_id,
        task_id=control.task_id,
        kind=OutboxKind.CONTROL,
        body={
            "type": "task.control",
            "operation": control.operation.value,
            "control_id": control.control_id,
            "task_id": control.task_id,
        },
        body_hash="0" * 64,
        owner_epoch=control.target_epoch,
        control_id=control.control_id,
        created_at=control.created_at,
        updated_at=control.updated_at,
    )


def _input_records() -> tuple[MissionInput, MissionInputAttempt]:
    """One committed input and its A1 assignment, the records the missing copy would write."""
    when = _now()
    return (
        MissionInput(
            task_id=TASK,
            event_id=EVENT,
            input_kind="event",
            ledger_seq=1,
            registered_at=when,
            updated_at=when,
        ),
        MissionInputAttempt(
            input_key=LOGICAL_INPUT,
            task_id=TASK,
            binding=BINDING_A1,
            owner_epoch=EPOCH_A1,
            dispatch_id=DISPATCH_A1,
            attempt_id=ATTEMPT_A1,
            send_message_id=new_ulid(),
            created_at=when,
        ),
    )


def _message(
    payload: MissionToCorePayload,
    *,
    owner_epoch: int = EPOCH_A1,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
) -> MissionToCore:
    """One inbound envelope, carrying the execution pair only when the wire format asks."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=TASK,
        owner_epoch=owner_epoch,
        task_revision=REVISION,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=_now(),
        type=payload.type,
        payload=payload,
    )


async def _commit(
    built: helpers.Built,
    *,
    records: tuple[MissionRecord, ...] = (),
    intents: tuple[MissionOutbox, ...] = (),
) -> MissionCommitted:
    """Publish one plan through the real ``Committer`` seam, the only way state ever changes."""
    committer = built.committer
    assert committer is not None
    return await committer.commit_mission(
        SPACE, MissionCommit(records=records, intents=intents), trigger="test.seed"
    )


async def _seed(built: helpers.Built, *records: MissionRecord) -> MissionCommitted:
    """Commit records through the real ``Committer`` seam, the only way state ever changes."""
    return await _commit(built, records=tuple(records))


async def _seed_pause(
    built: helpers.Built, *, at_lifecycle: TaskLifecycle, task: MissionTask | None = None
) -> MissionCommitted:
    """Commit the pause no ``src/`` path produces: the task, its control and its send intent."""
    paused, control, intent = _pause_records(
        task if task is not None else _task(), at_lifecycle=at_lifecycle
    )
    return await _commit(built, records=(paused, control), intents=(intent,))


async def _record(built: helpers.Built, key: str) -> MissionRecord:
    """One committed mission record, parsed by its own key prefix."""
    stored = await built.state.get(SPACE, key)
    assert stored is not None, f"no committed record at {key}"
    return parse_mission_record(stored.key, stored.value)


async def _task_of(built: helpers.Built) -> MissionTask:
    """The committed task record."""
    found = await _record(built, keys.task_key(TASK))
    assert isinstance(found, MissionTask)
    return found


async def _attempt_of(built: helpers.Built, attempt_id: str = ATTEMPT_A1) -> MissionAttempt:
    """One committed attempt record."""
    found = await _record(built, keys.attempt_key(attempt_id))
    assert isinstance(found, MissionAttempt)
    return found


async def _control_of(built: helpers.Built, control_id: str = CONTROL) -> MissionControl:
    """The committed control record."""
    found = await _record(built, keys.control_key(control_id))
    assert isinstance(found, MissionControl)
    return found


async def _outbox_of(built: helpers.Built, message_id: str = CONTROL_MESSAGE) -> MissionOutbox:
    """The committed send intent for one message id."""
    found = await _record(built, keys.outbox_key(message_id))
    assert isinstance(found, MissionOutbox)
    return found


async def _input_of(built: helpers.Built) -> MissionInput:
    """The committed logical input, keyed ``(task, event, kind)``."""
    found = await _record(built, INPUT_KEY)
    assert isinstance(found, MissionInput)
    return found


async def _assignment_of(built: helpers.Built) -> MissionInputAttempt:
    """A1's committed progress record for the input it was sent."""
    found = await _record(built, DELIVERY_KEY)
    assert isinstance(found, MissionInputAttempt)
    return found


async def _keys_of(built: helpers.Built, prefix: str) -> tuple[str, ...]:
    """Every committed key under one mission prefix, for absence assertions."""
    return tuple(record.key for record in await built.state.list(SPACE, prefix=prefix))


async def _submit(built: helpers.Built, message: MissionToCore) -> SubmitReceipt:
    """Hand one message to the Core the way Missions does: through the real bridge and lane."""
    return await built.runtime.missions.submit(message)


@pytest.mark.anyio
async def test_a_pause_is_committed_as_pausing_and_no_message_can_commission_one(
    tmp_path: Path,
) -> None:
    """Leg 1: ``pausing`` is a committed record, and no inbound message can ask for one.

    The transition is the pure function's: ``next_step(running, running, pause)`` reports
    ``pausing``, keeps the execution it is about (the intent stops nothing), retains pending input
    and releases no lock. The commit that follows is asserted to carry exactly that lifecycle,
    together with a control whose ``target_epoch``/``target_attempts`` name the execution being
    stopped and a durable send intent that stays owed.

    The honest limit: nothing in ``src/`` produces this commit, so there is no pause request to
    receipt. ``MissionControl`` is only ever written by restart recovery, and only with
    ``start``/``resume``; the wire format's only control-carrying type is Core → Missions. The
    pause is therefore seeded through the real ``Committer``, and the COMMITTED receipt this test
    does read back belongs to a status report — which publishes no control at all.
    """
    built = helpers.build_runtime(tmp_path)
    step = lifecycle.next_step(
        TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, LifecycleAction.PAUSE
    )
    assert step.accepted is True
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.PAUSING
    assert step.execution is ExecutionCondition.RUNNING, "the intent does not stop anything"
    assert step.retain_pending is True
    assert step.release_locks is False

    await _seed(built, _task(), _attempt())
    await built.runtime.start()
    try:
        before = await built.state.version(SPACE)
        committed = await _seed_pause(built, at_lifecycle=step.lifecycle, task=_task())

        assert committed.version == before + 1, "one commit carries the record and its intent"
        task = await _task_of(built)
        assert task.lifecycle is step.lifecycle
        assert task.lifecycle is TaskLifecycle.PAUSING
        assert task.current_pair == (DISPATCH_A1, ATTEMPT_A1), "a pause names what it stops"
        control = await _control_of(built)
        assert control.operation is ControlOperation.PAUSE
        assert control.state is ControlState.COMMITTED, "committed is not applied"
        assert control.target_epoch == EPOCH_A1
        assert control.target_attempts == (ATTEMPT_A1,)
        assert control.stop_deadline_at is not None
        intent = await _outbox_of(built)
        assert intent.kind is OutboxKind.CONTROL
        assert intent.state is OutboxState.PENDING, "the intent is owed until it is answered"
        assert intent.control_id == control.control_id
        assert lifecycle.possibly_live(task.lifecycle, task.execution) is True
        assert task.startable is False, "nothing may start over a task being paused"

        # No Missions -> Core type asks for a control, so no receipt for a pause can exist.
        assert "task.control" not in MISSION_TO_CORE_TYPES
        assert "task.control" in CORE_TO_MISSION_TYPES
        with pytest.raises(MissionProtocolError) as raised:
            parse_mission_to_core({"type": "control.request"})
        assert raised.value.error.code is MissionErrorCode.UNKNOWN_TYPE
        controls_before = await _keys_of(built, keys.CONTROLS_PREFIX)

        report = await _submit(
            built,
            _message(
                ExecutionStatusPayload(status=ExecutionCondition.RUNNING, status_sequence=2),
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )
        assert report.status is SubmitStatus.COMMITTED
        assert report.error is None
        assert await _keys_of(built, keys.CONTROLS_PREFIX) == controls_before
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSING
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_received_acknowledgement_and_an_observed_stop_are_not_a_pause(
    tmp_path: Path,
) -> None:
    """Leg 2: ``received`` is transport, and an observation is not a confirmation.

    The task is committed ``pausing`` with its input in flight. An ``input.progress`` carrying
    ``received`` is answered COMMITTED — the receipt is a real durable fact — and moves neither
    the assignment nor the logical input: both keep ``received``, with no processing or processed
    instant, and the control stays ``committed``. An ``execution.status`` reporting ``stopped``
    goes one step further and is still not a pause: it records the owner's observation in the
    condition column and writes no ``stop_confirmed_at``.

    The honest limit: ``MissionTask`` has no ``stop_confirmed_at`` field at all — only the attempt
    record carries one — so "the task has no confirmation" is asserted as "no attempt of this task
    has one, and the field does not exist on the task model", plus the lifecycle that never moved.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _attempt(), *_input_records())
    await built.runtime.start()
    try:
        await _seed_pause(built, at_lifecycle=TaskLifecycle.PAUSING)

        ack = await _submit(
            built,
            _message(
                InputProgressPayload(
                    delivery_keys=(DELIVERY_KEY, INPUT_KEY), phase=InputPhase.RECEIVED
                ),
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )

        assert ack.status is SubmitStatus.COMMITTED
        assert ack.error is None
        assignment = await _assignment_of(built)
        assert assignment.phase is InputPhase.RECEIVED
        assert assignment.processing_at is None
        assert assignment.processed_at is None
        assert (await _input_of(built)).phase is InputPhase.RECEIVED
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSING
        assert (await _attempt_of(built)).stop_confirmed_at is None
        assert (await _control_of(built)).state is ControlState.COMMITTED
        assert "stop_confirmed_at" not in MissionTask.model_fields

        observed = await _submit(
            built,
            _message(
                ExecutionStatusPayload(status=ExecutionCondition.STOPPED, status_sequence=2),
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )

        assert observed.status is SubmitStatus.COMMITTED
        seen = await _attempt_of(built)
        assert seen.condition is ExecutionCondition.STOPPED, "a status records the observation"
        assert seen.stop_confirmed_at is None, "an observation is not a confirmation"
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSING
        # What the story expects a confirmed stop to write, and what no message wrote:
        confirmed = lifecycle.next_step(
            TaskLifecycle.PAUSING, ExecutionCondition.STOPPED, LifecycleAction.STOP_CONFIRMED
        )
        assert confirmed.lifecycle is TaskLifecycle.PAUSED
        assert confirmed.changed is True
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_only_a_stopped_control_result_confirms_the_pause_and_leaves_the_task_paused(
    tmp_path: Path,
) -> None:
    """Leg 3: ``applied`` and ``unknown`` confirm nothing; ``stopped`` confirms the attempt.

    Three results for the same committed pause. ``applied`` says the control arrived, so nothing
    about the attempt's condition or its stop window moves, and only the reconciliation records
    what was reported. ``unknown`` is a stop with no proof: it records itself as such, keeps the
    condition and the window it still owes, and confirms nothing. Only ``stopped``
    writes ``stop_confirmed_at`` on the attempt, clears the control's deadline and moves the task
    from ``pausing`` to ``paused`` with a confirmed-stopped execution, in the one clock read that
    stamps the attempt and the control. That pair is what a pause is made of, and ``paused`` with a
    stopped execution is the one lifecycle a later resume may start from again (§13.2, L02).

    Restart recovery then finds nothing to inspect and nothing to hold, still owes the pause
    delivery, and resumes nothing: this task records no checkpoint, and §17 step 7 only resumes a
    paused task whose checkpoint and scopes it can re-verify.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _attempt())
    await built.runtime.start()
    try:
        await _seed_pause(built, at_lifecycle=TaskLifecycle.PAUSING)

        arrival = await _submit(
            built,
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE, result=ControlResultValue.APPLIED
                ),
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )

        assert arrival.status is SubmitStatus.COMMITTED
        assert arrival.error is None
        applied = await _control_of(built)
        assert applied.state is ControlState.APPLIED, "applied is the control, not the effect"
        assert applied.blocked_reason is None
        untouched = await _attempt_of(built)
        assert untouched.condition is ExecutionCondition.RUNNING, "applied is not a stop"
        # What the reconciliation reported is recorded whether the result named its attempt in a
        # disposition or once in the envelope pair; the condition and the window are what stay put.
        assert untouched.reconcile_result == ControlResultValue.APPLIED.value
        assert untouched.stop_confirmed_at is None
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSING

        unproven = await _submit(
            built,
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE,
                    result=ControlResultValue.UNKNOWN,
                    attempts=(
                        AttemptDisposition(
                            dispatch_id=DISPATCH_A1,
                            attempt_id=ATTEMPT_A1,
                            disposition=ControlResultValue.UNKNOWN,
                        ),
                    ),
                )
            ),
        )

        assert unproven.status is SubmitStatus.COMMITTED
        unconfirmed = await _attempt_of(built)
        assert unconfirmed.condition is ExecutionCondition.RUNNING, "unknown is not a stop"
        assert unconfirmed.stop_confirmed_at is None
        assert unconfirmed.reconcile_result == ControlResultValue.UNKNOWN.value
        held_open = await _control_of(built)
        assert held_open.state is ControlState.UNKNOWN
        assert held_open.stop_deadline_at is not None, "an unproven stop still owes its window"

        stopped = await _submit(
            built,
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE,
                    result=ControlResultValue.STOPPED,
                    attempts=(
                        AttemptDisposition(
                            dispatch_id=DISPATCH_A1,
                            attempt_id=ATTEMPT_A1,
                            disposition=ControlResultValue.STOPPED,
                        ),
                    ),
                )
            ),
        )

        assert stopped.status is SubmitStatus.COMMITTED
        assert stopped.error is None
        confirmed = await _attempt_of(built)
        assert confirmed.condition is ExecutionCondition.STOPPED
        assert confirmed.stop_confirmed_at is not None
        assert confirmed.reconcile_result == ControlResultValue.STOPPED.value
        settled = await _control_of(built)
        assert settled.state is ControlState.STOPPED
        assert settled.stop_deadline_at is None
        assert settled.blocked_reason is None
        assert confirmed.stop_confirmed_at == settled.updated_at, "one clock read stamps both"

        # The written pause, not an owed one: the verified stop moves the task out of ``pausing``.
        task = await _task_of(built)
        assert task.lifecycle is TaskLifecycle.PAUSED, "a verified stop is what a pause is made of"
        assert task.execution is ExecutionCondition.STOPPED
        assert task.startable is True, "a confirmed stop is what makes a resume lawful again"

        before = await built.state.version(SPACE)
        resumption = await built.core.resume_missions(SPACE)

        assert resumption.survey.inspect == (), "a confirmed stop needs no inspection"
        assert resumption.survey.resume == (), "no recorded checkpoint, so nothing is resumed"
        # A paused task recovery cannot resume is blocked by name, never silently dropped: the
        # hold says why, and it survives the restart as an explicit reason rather than a guess.
        assert len(resumption.survey.held) == 1
        assert resumption.survey.held[0].startswith(f"{TASK}: ")
        assert "no checkpoint" in resumption.survey.held[0]
        assert resumption.survey.owed == (CONTROL_MESSAGE,), "the pause delivery is still owed"
        assert resumption.version == before + 1, "recovery re-arms that one intent"
        rearmed = await _outbox_of(built)
        assert rearmed.state is OutboxState.PENDING
        assert rearmed.next_due_at is not None
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSED
        assert await _keys_of(built, keys.ATTEMPTS_PREFIX) == (keys.attempt_key(ATTEMPT_A1),)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_pending_input_is_not_lost_or_silently_advanced_when_the_task_is_paused(
    tmp_path: Path,
) -> None:
    """Leg 4: an acknowledgement cannot advance a phase, and a paused task keeps its backlog.

    The input and its A1 assignment are seeded (the ledger → mission copy this checkout lacks
    would have written them) and the task is committed ``paused`` with a confirmed stop.
    ``input.progress`` carrying ``received`` is answered COMMITTED and moves neither record: the
    assignment and the logical input keep ``received``, and the input is still open, still pending
    in the committed snapshot and still inside a scan window, so it stays available to replay.

    The reason is structural and asserted as such: ``advance_phase`` takes no acknowledgement
    argument, so an ACK cannot reach a phase even by mistake, and only verified processing
    evidence reaches ``processed``.

    The honest limit, in the other direction: ``_on_input`` never consults the task's lifecycle,
    so a Mission that *claims* ``processing`` does move a paused task's input to ``processing``.
    This test asserts that truth rather than the refusal the story wants; the missing guard is a
    ``pausing``/``paused`` check that the handler does not have.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(
        built,
        _task(
            lifecycle=TaskLifecycle.PAUSED,
            execution=ExecutionCondition.STOPPED,
            binding=_binding(status=ExecutionCondition.STOPPED),
        ),
        _attempt(condition=ExecutionCondition.STOPPED, stop_confirmed_at=_now()),
        *_input_records(),
    )
    await built.runtime.start()
    try:
        parameters = inspect.signature(inputs.advance_phase).parameters
        assert "ack" not in parameters, "an ACK cannot move a phase: it is not an input"
        assert "acknowledged" not in parameters
        assert inputs.advance_phase(InputPhase.RECEIVED).changed is False
        verified = inputs.advance_phase(
            InputPhase.RECEIVED, processing_evidence=True, receipts_verified=True
        )
        assert verified.phase is InputPhase.PROCESSED

        ack = await _submit(
            built,
            _message(
                InputProgressPayload(
                    delivery_keys=(DELIVERY_KEY, INPUT_KEY), phase=InputPhase.RECEIVED
                )
            ),
        )

        assert ack.status is SubmitStatus.REJECTED
        assert ack.error is not None
        assert ack.error.code.value == "not_ready"
        assignment = await _assignment_of(built)
        assert assignment.phase is InputPhase.RECEIVED
        assert assignment.processing_at is None
        assert assignment.processed_at is None
        logical = await _input_of(built)
        assert logical.phase is InputPhase.RECEIVED
        assert logical.open is True, "the input is still owed a delivery, not lost"
        read = await built.runtime.missions.get_snapshot(SPACE, TASK)
        assert read.snapshot is not None
        assert read.snapshot.lifecycle is TaskLifecycle.PAUSED
        assert read.snapshot.pending_count == 1, "the paused task keeps it in the pending set"
        assert read.snapshot.backlog is False
        assert inputs.scan_window(1, 0, room=10).limit == 1, "and it is still replayable"

        claim = await _submit(
            built,
            _message(
                InputProgressPayload(delivery_keys=(DELIVERY_KEY,), phase=InputPhase.PROCESSING),
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )

        assert claim.status is SubmitStatus.REJECTED
        assert claim.error is not None
        assert claim.error.code.value == "not_ready"
        claimed = await _assignment_of(built)
        assert claimed.phase is InputPhase.RECEIVED, "paused execution cannot change inputs"
        assert claimed.processing_at is None
        assert (await _task_of(built)).lifecycle is TaskLifecycle.PAUSED
        assert (await _input_of(built)).phase is InputPhase.RECEIVED, "a claim touches one record"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_resume_reverifies_and_commits_one_control_that_binds_a2(tmp_path: Path) -> None:
    """Leg 5a: ``resume_missions`` re-reads the space and commits one resume that BINDS a new run.

    A task committed ``paused`` with a confirmed-stopped A1 and a checkpoint is resumed: the
    survey names it under ``resume``, and the single commit publishes a ``resume`` control at the
    task's own epoch and revision, its durable send intent, the A2 attempt, and the task rebound to
    A2 — all in one commit, before anything is delivered (§2: the Core commits the task/execution
    binding first, and the Host only then delivers the control). That order is what makes the
    control executable at all: the Missions side has no pair of its own to adopt, so a control
    that arrived without a committed binding would name an execution the Core does not know.

    A second call commits no second control while that intent is owed, and the rebound task is not
    startable any more, so resume can never double-start.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(
        built,
        _task(
            lifecycle=TaskLifecycle.PAUSED,
            execution=ExecutionCondition.STOPPED,
            binding=_binding(status=ExecutionCondition.STOPPED),
            checkpoint_ref="checkpoint:a1",
        ),
        _attempt(condition=ExecutionCondition.STOPPED, stop_confirmed_at=_now()),
    )
    before = await built.state.version(SPACE)

    resumption = await built.core.resume_missions(SPACE)

    assert isinstance(resumption, MissionResumption)
    assert resumption.survey.space == SPACE
    assert resumption.survey.resume == (TASK,)
    assert resumption.survey.held == ()
    assert resumption.survey.inspect == (), "a confirmed stop needs no inspection"
    assert resumption.version == before + 1, "one commit carries the control, its intent and A2"

    controls = await built.state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    assert len(controls) == 1
    control = MissionControl.model_validate(dict(controls[0].value))
    assert control.operation is ControlOperation.RESUME
    assert control.state is ControlState.COMMITTED
    assert control.target_epoch == EPOCH_A1
    assert control.request_revision == REVISION
    intents = await built.state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
    assert [record.key for record in intents] == [keys.outbox_key(control.message_id)]
    intent = MissionOutbox.model_validate(dict(intents[0].value))
    assert intent.state is OutboxState.PENDING
    assert intent.control_id == control.control_id

    task = await _task_of(built)
    assert task.lifecycle is TaskLifecycle.RUNNING, "a resume binds the execution it starts"
    assert task.execution is ExecutionCondition.STARTING
    pair = task.current_pair
    assert pair is not None
    assert pair != (DISPATCH_A1, ATTEMPT_A1), "a resume never reuses the stopped attempt"
    assert (intent.dispatch_id, intent.attempt_id) == pair, "the intent names the bound pair"

    # The old attempt survives as history and the new one is committed beside it, both readable.
    assert await _keys_of(built, keys.ATTEMPTS_PREFIX) == tuple(
        sorted((keys.attempt_key(ATTEMPT_A1), keys.attempt_key(pair[1])))
    )
    a2 = await _attempt_of(built, pair[1])
    assert a2.dispatch_id == pair[0]
    assert a2.condition is ExecutionCondition.STARTING
    assert a2.owner_epoch == EPOCH_A1
    assert a2.start_revision == REVISION

    # What the Host receives renders as a deliverable resume control naming that same pair.
    message = parse_mission_message(dict(intent.body))
    assert isinstance(message, CoreToMission)
    assert message.type == "task.control"
    assert isinstance(message.payload, TaskControlPayload)
    assert message.payload.operation is ControlOperation.RESUME
    assert message.payload.control_id == control.control_id
    assert (message.dispatch_id, message.attempt_id) == pair

    second = await built.core.resume_missions(SPACE)

    assert second.survey.resume == (), "a resume intent still owed is re-sent, never doubled"
    assert len(await built.state.list(SPACE, prefix=keys.CONTROLS_PREFIX)) == 1
    assert await _keys_of(built, keys.OUTBOX_PREFIX) == (keys.outbox_key(control.message_id),)
    assert (await _outbox_of(built, control.message_id)).state is OutboxState.PENDING
    assert (await _task_of(built)).current_pair == pair, "and no second attempt is bound"
    assert len(await built.state.list(SPACE, prefix=keys.ATTEMPTS_PREFIX)) == 2


@pytest.mark.anyio
async def test_a_late_status_from_a1_cannot_clear_a2_or_remove_the_workspace(
    tmp_path: Path,
) -> None:
    """Leg 5b: A1's late report is history; A2's binding and the workspace stand.

    A2 is the current pair (seeded, because no producer binds an attempt). A late
    ``execution.status`` from A1, in A1's own epoch and with a higher sequence, is accepted and
    recorded against A1 only: the task's lifecycle, execution and binding stay A2's, and A2's
    record is untouched. The pure layer says the same thing — a claim from A1's pair is
    ``superseded`` against A2's binding, and the assignment key differs per binding, so an A1
    acknowledgement cannot even address A2's progress.

    The workspace, and where this checkout corrected the story: cleanup does exist, but it is keyed
    on *dispatch* records and never on a mission. ``DispatchRunner.sweep`` removes every ULID-named
    workspace whose dispatch no record calls in flight, and ``_run`` removes one once its
    dispatch's review is final; neither is reachable from a mission message and neither reads a
    mission task. So a workspace made before ``start`` is swept away here (A1 has no dispatch
    record at all), while a workspace made after it survives the late status with its
    ``workspace_ref`` unchanged. That is evidence that the late report removes nothing; it is not
    evidence that a restart spares the directory, and the sweep half is asserted so that limit is
    a fact of the test rather than a hope.
    """
    built = helpers.build_runtime(tmp_path)
    sandbox = Sandbox(tmp_path)
    doomed = sandbox.reopen(DISPATCH_A1)
    current = _binding(DISPATCH_A2, ATTEMPT_A2, status_sequence=3)
    await _seed(
        built,
        _task(
            lifecycle=TaskLifecycle.RUNNING,
            binding=current,
            owner_epoch=EPOCH_A2,
        ),
        _attempt(),
        _attempt(
            attempt_id=ATTEMPT_A2,
            dispatch_id=DISPATCH_A2,
            owner_epoch=EPOCH_A2,
            status_sequence=3,
        ),
    )
    await built.runtime.start()
    try:
        assert not doomed.is_dir(), "start sweeps a ULID workspace whose dispatch is unknown"
        assert sandbox.workspaces() == ()
        workspace = sandbox.reopen(DISPATCH_A1)
        await _seed(
            built,
            _task(
                lifecycle=TaskLifecycle.RUNNING,
                binding=current,
                owner_epoch=EPOCH_A2,
                workspace_ref=str(workspace),
            ),
        )

        late = await _submit(
            built,
            _message(
                ExecutionStatusPayload(status=ExecutionCondition.STOPPED, status_sequence=9),
                owner_epoch=EPOCH_A1,
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
            ),
        )

        assert late.status is SubmitStatus.COMMITTED
        assert late.error is None
        old = await _attempt_of(built, ATTEMPT_A1)
        assert old.condition is ExecutionCondition.STOPPED, "A1's own record takes its report"
        assert old.liveness_at is not None
        successor = await _attempt_of(built, ATTEMPT_A2)
        assert successor.condition is ExecutionCondition.RUNNING
        assert successor.status_sequence == 3
        assert successor.stop_confirmed_at is None

        task = await _task_of(built)
        assert task.lifecycle is TaskLifecycle.RUNNING, "A1's stop is not A2's"
        assert task.execution is ExecutionCondition.RUNNING
        assert task.current_pair == (DISPATCH_A2, ATTEMPT_A2)
        assert task.owner_epoch == EPOCH_A2
        assert task.workspace_ref == str(workspace)

        verdict = inputs.claim_verdict(
            inputs.Claim(
                owner_epoch=EPOCH_A1,
                dispatch_id=DISPATCH_A1,
                attempt_id=ATTEMPT_A1,
                status_sequence=99,
            ),
            binding=current,
            task_epoch=EPOCH_A2,
        )
        assert verdict is inputs.ClaimVerdict.SUPERSEDED
        binding_a2 = keys.binding_key(EPOCH_A2, DISPATCH_A2, ATTEMPT_A2)
        assert binding_a2 != BINDING_A1
        assert keys.input_attempt_key(LOGICAL_INPUT, binding_a2) != DELIVERY_KEY

        assert sandbox.path(DISPATCH_A1).is_dir(), "the late status removed no directory"
        assert sandbox.workspaces() == (DISPATCH_A1,)
        assert (await _task_of(built)).workspace_ref == str(workspace)
        # Why the sweep above could take it and this message could not: cleanup reads dispatch
        # records, and this space has none — the message path never reads a directory at all.
        assert await _keys_of(built, "dispatches/") == ()
    finally:
        await built.runtime.stop()
