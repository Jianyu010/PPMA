"""Owner operations and protocol messages reach the same pair through one authority (#1519).

The owner path (``MissionOperations``) authorizes a pause/revoke; the protocol path
(``MissionMessages``) records what its peer observed. They used to write ``lifecycle`` and
``execution`` by hand in different places, so the same story could leave two different pairs.
This table drives both entry points over the same committed state and asserts the pair, the lock
record and whether the space moved. Confirmed and unconfirmed stops, repeated controls, terminal
messages and stale epochs are the four divergence classes the issue names.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from ppma.common.mission_protocol import (
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    ExecutionBinding,
    ExecutionCondition,
    ExecutionStatusPayload,
    MissionErrorCode,
    TaskLifecycle,
)
from ppma.core.facade.mission_messages import sender_key
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionRecord
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.hyper_agent.ports.harness import DispatchOutcome
from tests.core.facade.test_mission_messages import (
    AT,
    ATTEMPT_ID,
    CONTROL_MESSAGE_ID,
    DISPATCH_ID,
    SECOND_ATTEMPT_ID,
    SPACE,
    TASK_ID,
    Harness,
    _control,
    _disposition,
    _lock,
    _message,
    _route,
)

LOCK_KEY = keys.lock_key("thesis")
"""The one lock every row seeds, so a release decision is visible on one record."""


@dataclass(frozen=True)
class Row:
    """One story: the committed pair, the entry point, the evidence, and what must result."""

    name: str
    entry: str
    operation: ControlOperation | None
    lifecycle: TaskLifecycle
    execution: ExecutionCondition | None
    evidence: ExecutionCondition | None
    expected_lifecycle: TaskLifecycle
    expected_execution: ExecutionCondition | None
    releases: bool
    bound: bool
    commits: bool


ROWS: tuple[Row, ...] = (
    Row(
        "an owner revoke without a stop proof keeps the lock",
        "owner",
        ControlOperation.REVOKE,
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        None,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        releases=False,
        bound=True,
        commits=True,
    ),
    Row(
        "an owner pause commits pausing and keeps running",
        "owner",
        ControlOperation.PAUSE,
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        None,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        releases=False,
        bound=True,
        commits=True,
    ),
    Row(
        "a repeated owner pause commits nothing",
        "owner",
        ControlOperation.PAUSE,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        None,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        releases=False,
        bound=True,
        commits=False,
    ),
    Row(
        "an owner revoke of an idle paused task settles and releases",
        "owner",
        ControlOperation.REVOKE,
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        None,
        TaskLifecycle.REVOKED,
        ExecutionCondition.STOPPED,
        releases=True,
        bound=False,
        commits=True,
    ),
    Row(
        "a repeated owner revoke keeps an unconfirmed lock",
        "owner",
        ControlOperation.REVOKE,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        None,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        releases=False,
        bound=False,
        commits=False,
    ),
    Row(
        "a revoke result with a proven stop revokes and releases",
        "protocol",
        ControlOperation.REVOKE,
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.STOPPED,
        TaskLifecycle.REVOKED,
        ExecutionCondition.STOPPED,
        releases=True,
        bound=True,
        commits=True,
    ),
    Row(
        "a revoke result without proof moves no pair and keeps the lock",
        "protocol",
        ControlOperation.REVOKE,
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.UNKNOWN,
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        releases=False,
        bound=True,
        commits=True,
    ),
    Row(
        "a pause result with a proven stop pauses and releases",
        "protocol",
        ControlOperation.PAUSE,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.STOPPED,
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        releases=True,
        bound=True,
        commits=True,
    ),
    Row(
        "a pause result without proof stays pausing and keeps the lock",
        "protocol",
        ControlOperation.PAUSE,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.UNKNOWN,
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        releases=False,
        bound=True,
        commits=True,
    ),
    Row(
        "a later proven stop settles an already revoked task's lock",
        "protocol",
        ControlOperation.REVOKE,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        ExecutionCondition.STOPPED,
        TaskLifecycle.REVOKED,
        ExecutionCondition.STOPPED,
        releases=True,
        bound=True,
        commits=True,
    ),
    Row(
        "an unproven result never settles a revoked task",
        "protocol",
        ControlOperation.REVOKE,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        ExecutionCondition.UNKNOWN,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        releases=False,
        bound=True,
        commits=True,
    ),
    Row(
        "a status on a terminal task moves no pair",
        "status",
        None,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        ExecutionCondition.RUNNING,
        TaskLifecycle.REVOKED,
        ExecutionCondition.UNKNOWN,
        releases=False,
        bound=True,
        commits=True,
    ),
)


def _binding(*, status: ExecutionCondition) -> ExecutionBinding:
    """The binding the task is running now, mirroring its recorded execution."""
    return ExecutionBinding(
        dispatch_id=DISPATCH_ID,
        attempt_id=ATTEMPT_ID,
        status=status,
        status_sequence=1,
        start_revision=0,
    )


async def _seed(harness: Harness, row: Row) -> None:
    """Commit the pair, the attempt behind it, one lock and (for a result) one control."""
    status = row.execution if row.execution is not None else ExecutionCondition.UNKNOWN
    binding = _binding(status=status) if row.bound else None
    records: list[MissionRecord] = [
        await harness.task(
            lifecycle=row.lifecycle,
            execution=row.execution,
            binding=binding,
        ),
        await harness.attempt(condition=status),
        _lock(TASK_ID),
    ]
    if row.entry == "protocol":
        assert row.operation is not None
        records.append(_control(operation=row.operation, target_attempts=(ATTEMPT_ID,)))
    await harness.seed(*records)


async def _apply(harness: Harness, row: Row) -> None:
    """Drive the entry point this row names."""
    if row.entry == "owner":
        assert row.operation is not None
        operations = MissionOperations(
            harness.committer,
            harness.state,
            harness.ledger,
            ids=lambda: next(harness.ids),
            clock=lambda: AT,
        )
        await operations.handle(
            SPACE,
            MissionOperation(
                kind=f"mission.{row.operation.value}",
                task_id=TASK_ID,
                expected_revision=0,
                expected_epoch=0,
            ),
        )
        return
    if row.entry == "protocol":
        assert row.operation is not None
        assert row.evidence is not None
        payload = ControlResultPayload(
            control_message_id=CONTROL_MESSAGE_ID,
            result=ControlResultValue(row.evidence.value),
            attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue(row.evidence.value)),),
        )
        await harness.handle(_message(payload))
        return
    assert row.evidence is not None
    await harness.handle(
        _message(
            ExecutionStatusPayload(status=row.evidence, status_sequence=2),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
    )


@pytest.mark.anyio
@pytest.mark.parametrize("row", ROWS, ids=[row.name for row in ROWS])
async def test_owner_and_protocol_entries_reach_the_same_pair(row: Row) -> None:
    """Both entry points leave the authority's pair, lock state and commit count (#1519)."""
    harness = Harness()
    await _seed(harness, row)
    before = await harness.state.version(SPACE)

    await _apply(harness, row)

    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["lifecycle"] == row.expected_lifecycle.value
    assert task["execution"] == (
        None if row.expected_execution is None else row.expected_execution.value
    )
    assert await harness.absent(LOCK_KEY) is row.releases
    assert await harness.state.version(SPACE) == before + (1 if row.commits else 0)


@pytest.mark.anyio
async def test_the_owner_entry_refuses_a_stale_epoch_without_committing() -> None:
    """A control aimed at an owner epoch the task moved past is refused, not applied."""
    harness = Harness()
    row = ROWS[0]
    await _seed(harness, row)
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: AT,
    )
    before = await harness.state.version(SPACE)

    with pytest.raises(ValueError, match="task owner changed"):
        await operations.handle(
            SPACE,
            MissionOperation(kind="mission.revoke", task_id=TASK_ID, expected_epoch=7),
        )

    assert await harness.state.version(SPACE) == before


@pytest.mark.anyio
async def test_the_protocol_entry_refuses_a_stale_epoch_without_moving_the_pair() -> None:
    """The same fence on the message side: a stale owner epoch answers nothing."""
    harness = Harness()
    await _seed(harness, ROWS[5])
    before = await harness.state.version(SPACE)
    message = _message(
        ControlResultPayload(
            control_message_id=CONTROL_MESSAGE_ID,
            result=ControlResultValue.STOPPED,
            attempts=(_disposition(ATTEMPT_ID),),
        ),
        owner_epoch=7,
    )

    await harness.handle(message)

    receipt = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
    assert receipt["error"]["code"] == MissionErrorCode.STALE_OWNER.value
    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["lifecycle"] == TaskLifecycle.RUNNING.value
    assert task["execution"] == ExecutionCondition.RUNNING.value
    assert not await harness.absent(LOCK_KEY), "a refused message releases nothing"
    assert await harness.state.version(SPACE) == before + 1, "only the refusal's receipt moved"


@pytest.mark.anyio
async def test_a_revoke_result_retires_routes_even_when_the_lock_must_stay() -> None:
    """F1 (#1519): route retirement follows the lifecycle, the release follows the evidence.

    Revocation ends authorization, so a task left ``revoked`` must own no delivering route even
    when its stop is unproven and its lock record has to stay. Gating both effects on one flag
    would leave the peer feeding input to a task that no longer accepts it.
    """
    harness = Harness()
    await harness.seed(
        await harness.task(
            lifecycle=TaskLifecycle.REVOKED,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding(status=ExecutionCondition.UNKNOWN),
        ),
        # The bound attempt is already settled, so nothing is unreconciled; the revoke result
        # answers an older attempt, so it proves nothing about the execution recorded on the task.
        await harness.attempt(condition=ExecutionCondition.STOPPED),
        await harness.attempt(attempt_id=SECOND_ATTEMPT_ID, condition=ExecutionCondition.STOPPED),
        _control(operation=ControlOperation.REVOKE, target_attempts=(SECOND_ATTEMPT_ID,)),
        _lock(TASK_ID),
        _route(),
    )

    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(SECOND_ATTEMPT_ID),),
            )
        )
    )

    route = await harness.stored(keys.route_key("route-1"))
    assert route["state"] == "retired", "a revoked task owns no delivering route"
    assert not await harness.absent(LOCK_KEY), "an unproven stop keeps the lock record"
    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["execution"] == ExecutionCondition.UNKNOWN.value


@pytest.mark.anyio
async def test_a_revoke_result_retires_routes_while_a_live_attempt_is_unreconciled() -> None:
    """F3 (#1519): an execution that may still be live is the last one that may deliver.

    A result that revokes the task but leaves a live attempt unanswered keeps the lock — nothing
    proves that process ended — but it must not keep the route either: revocation ended the
    authorization, and a route would feed input to work that is being revoked.
    """
    harness = Harness()
    await harness.seed(
        await harness.task(
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding(status=ExecutionCondition.UNKNOWN),
        ),
        # The bound attempt is live and this result does not answer it, so nothing about it is
        # proven; the settled attempt it does answer is an older execution of the same task.
        await harness.attempt(condition=ExecutionCondition.RUNNING),
        await harness.attempt(attempt_id=SECOND_ATTEMPT_ID, condition=ExecutionCondition.RUNNING),
        _control(operation=ControlOperation.REVOKE, target_attempts=(SECOND_ATTEMPT_ID,)),
        _lock(TASK_ID),
        _route(),
    )

    await harness.handle(
        _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(SECOND_ATTEMPT_ID),),
            )
        )
    )

    route = await harness.stored(keys.route_key("route-1"))
    assert route["state"] == "retired", "a revoked task owns no delivering route"
    assert not await harness.absent(LOCK_KEY), "an unreconciled execution keeps the lock record"
    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["lifecycle"] == TaskLifecycle.REVOKED.value
    assert task["execution"] == ExecutionCondition.UNKNOWN.value


@pytest.mark.anyio
async def test_a_status_proving_the_end_settles_a_terminal_tasks_execution() -> None:
    """F2 (#1519): a terminal task still records evidence that its execution ended.

    Only a status that would make a settled task live again is dropped. A ``stopped`` or
    ``failed`` line is the proof the release rule and recovery's view of a revoked task consume,
    so the pair keeps it, while no status ever releases a lock or moves a lifecycle.
    """
    harness = Harness()
    await harness.seed(
        await harness.task(
            lifecycle=TaskLifecycle.REVOKED,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding(status=ExecutionCondition.UNKNOWN),
        ),
        await harness.attempt(condition=ExecutionCondition.RUNNING),
        _lock(TASK_ID),
    )
    before = await harness.state.version(SPACE)

    await harness.handle(
        _message(
            ExecutionStatusPayload(status=ExecutionCondition.STOPPED, status_sequence=2),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
    )

    task = await harness.stored(keys.task_key(TASK_ID))
    assert task["lifecycle"] == TaskLifecycle.REVOKED.value
    assert task["execution"] == ExecutionCondition.STOPPED.value
    assert not await harness.absent(LOCK_KEY), "a status never releases a lock"
    assert await harness.state.version(SPACE) == before + 1


# ------------------------------------------------ the reviewed execution's settlement


@dataclass(frozen=True)
class SettlementRow:
    """One reviewed terminal execution: the pair it settles, and the pair it must leave."""

    name: str
    lifecycle: TaskLifecycle
    execution: ExecutionCondition
    watching: bool
    expected_lifecycle: TaskLifecycle
    expected_execution: ExecutionCondition = ExecutionCondition.STOPPED
    outcome: DispatchOutcome = DispatchOutcome.COMPLETED


SETTLEMENT_ROWS: tuple[SettlementRow, ...] = (
    SettlementRow(
        "a reviewed cycle completes a running task",
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        False,
        TaskLifecycle.COMPLETED,
    ),
    SettlementRow(
        "a reviewed result settles a committed pause instead of being dropped",
        TaskLifecycle.PAUSING,
        ExecutionCondition.RUNNING,
        False,
        TaskLifecycle.COMPLETED,
    ),
    SettlementRow(
        "a reviewed cycle that keeps the watch reports waiting",
        TaskLifecycle.WAITING,
        ExecutionCondition.WAITING,
        True,
        TaskLifecycle.WAITING,
    ),
    SettlementRow(
        "a reviewed result settles a task the pause already stopped",
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        False,
        TaskLifecycle.PAUSED,
    ),
    SettlementRow(
        "a reviewed result records the end a paused task's pair never proved",
        TaskLifecycle.PAUSED,
        ExecutionCondition.UNKNOWN,
        False,
        TaskLifecycle.PAUSED,
    ),
    SettlementRow(
        "a reviewed failure settles task, binding and attempt as failed",
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        False,
        TaskLifecycle.FAILED,
        ExecutionCondition.FAILED,
        DispatchOutcome.FAILED,
    ),
    SettlementRow(
        "a reviewed failure on a paused task keeps the failure it proved",
        TaskLifecycle.PAUSED,
        ExecutionCondition.UNKNOWN,
        False,
        TaskLifecycle.PAUSED,
        ExecutionCondition.FAILED,
        DispatchOutcome.FAILED,
    ),
    SettlementRow(
        "a reviewed deliverable never overwrites the end the record already proved",
        TaskLifecycle.PAUSED,
        ExecutionCondition.FAILED,
        False,
        TaskLifecycle.PAUSED,
        ExecutionCondition.FAILED,
    ),
    SettlementRow(
        "a reviewed failure never relabels a stop the record already proved",
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        False,
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        DispatchOutcome.FAILED,
    ),
    SettlementRow(
        "a reviewed stop keeps the stop the record already proved",
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        False,
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        DispatchOutcome.STOPPED,
    ),
    SettlementRow(
        "a reviewed cancellation on a paused task records the stop it proves",
        TaskLifecycle.PAUSED,
        ExecutionCondition.UNKNOWN,
        False,
        TaskLifecycle.PAUSED,
        ExecutionCondition.STOPPED,
        DispatchOutcome.STOPPED,
    ),
    SettlementRow(
        "a reviewed failure on a continuing watch keeps the failure the record proved",
        TaskLifecycle.WAITING,
        ExecutionCondition.FAILED,
        True,
        TaskLifecycle.WAITING,
        ExecutionCondition.FAILED,
        DispatchOutcome.FAILED,
    ),
    SettlementRow(
        "a reviewed failure keeps the stop a status line already proved",
        TaskLifecycle.RUNNING,
        ExecutionCondition.STOPPED,
        False,
        TaskLifecycle.FAILED,
        ExecutionCondition.STOPPED,
        DispatchOutcome.FAILED,
    ),
    SettlementRow(
        "a cancelled run settles the stop it proved, not its failure disposition",
        TaskLifecycle.RUNNING,
        ExecutionCondition.RUNNING,
        False,
        TaskLifecycle.FAILED,
        ExecutionCondition.STOPPED,
        DispatchOutcome.STOPPED,
    ),
    SettlementRow(
        "a reviewed deliverable keeps the failure the record already proved",
        TaskLifecycle.RUNNING,
        ExecutionCondition.FAILED,
        False,
        TaskLifecycle.COMPLETED,
        ExecutionCondition.FAILED,
    ),
)


async def _settle_reviewed(
    harness: Harness, row: SettlementRow, *, bound_elsewhere: bool = False
) -> dict[str, object] | None:
    """Seed one reviewed terminal execution and let the settlement decide the pair."""
    from dataclasses import asdict
    from datetime import timedelta

    from ppma.core import records
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.settlement import settle_result
    from ppma.core.mission_control.watch import WatchSpec
    from ppma_contracts.ids import new_ulid
    from tests.core.workers import helpers

    watch = (
        WatchSpec.model_validate(
            {
                "owner_entry": "situation",
                "until": AT + timedelta(days=8),
                "review_at": AT + timedelta(days=2),
                "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
            }
        )
        if row.watching
        else None
    )
    binding = _binding(status=row.execution)
    if bound_elsewhere:
        # A resume allocated the next attempt while the review was still in flight: the same
        # owner epoch, a binding that no longer names the reviewed execution (#1519 F12).
        binding = binding.model_copy(
            update={"attempt_id": SECOND_ATTEMPT_ID, "dispatch_id": new_ulid()}
        )
    task = await harness.task(
        lifecycle=row.lifecycle,
        execution=row.execution,
        binding=binding,
        watch=watch,
        source_dispatch_id=DISPATCH_ID,
    )
    await harness.seed(
        task, await harness.attempt(condition=ExecutionCondition.RUNNING), _lock(TASK_ID)
    )
    if bound_elsewhere:
        await harness.seed(
            await harness.attempt(
                attempt_id=SECOND_ATTEMPT_ID,
                dispatch_id=str(binding.dispatch_id),
                status_sequence=0,
                start_revision=1,
            )
        )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "staged_mission_results/" + ATTEMPT_ID,
                    {
                        "result": asdict(helpers.result(DISPATCH_ID, outcome=row.outcome)),
                        "reviewed": False,
                    },
                ),
                MissionWrite(records.dispatch_key(DISPATCH_ID), {"status": "completed"}),
            )
        ),
        trigger="test.seed",
    )

    commit = await settle_result(harness.state, SPACE, task, ATTEMPT_ID, None, now=AT)
    assert commit is not None
    await harness.committer.commit_mission(SPACE, commit, trigger="test.settle")
    return await harness.stored(keys.task_key(TASK_ID))


@pytest.mark.anyio
@pytest.mark.parametrize("row", SETTLEMENT_ROWS, ids=[row.name for row in SETTLEMENT_ROWS])
async def test_a_reviewed_execution_settles_through_the_one_authority(row: SettlementRow) -> None:
    """The review path no longer writes its own transition table (#1519).

    The expected pair is what ``next_step`` answers for the reviewed, ended execution: the
    completion step — then the acceptance of the reviewed outcome. A pair that step refuses is
    the owner's to settle, and the settlement must leave it exactly as it found it.
    """
    from ppma.core.mission_control.lifecycle import LifecycleAction, next_step
    from ppma.core.mission_control.locks import execution_ended

    step = next_step(row.lifecycle, row.execution, LifecycleAction.EXECUTION_COMPLETED)
    if step.accepted and not row.watching and execution_ended(step.execution):
        acceptance = (
            LifecycleAction.DELIVERABLE_ACCEPTED
            if row.outcome is DispatchOutcome.COMPLETED
            else LifecycleAction.FAILURE_ACCEPTED
        )
        accepted = next_step(step.lifecycle, step.execution, acceptance)
        assert accepted.accepted is True
        step = accepted
    assert row.expected_lifecycle is step.lifecycle

    task = await _settle_reviewed(Harness(), row)
    assert task is not None, "the reviewed result settled the task"
    assert task["lifecycle"] == row.expected_lifecycle.value
    assert task["execution"] == row.expected_execution.value


@pytest.mark.anyio
async def test_a_reviewed_failure_settles_task_binding_and_attempt_together() -> None:
    """The reviewed outcome is one condition the three records share (#1519).

    A settlement that records the attempt as ``stopped`` while the task and its binding read
    ``failed`` leaves consistency reporting a binding/attempt disagreement, so recovery holds the
    task it just settled.
    """
    from ppma.core.mission_control import keys as mission_keys

    harness = Harness()
    task = await _settle_reviewed(harness, SETTLEMENT_ROWS[5])
    assert task is not None
    assert task["lifecycle"] == TaskLifecycle.FAILED.value
    assert task["execution"] == ExecutionCondition.FAILED.value
    binding = task["binding"]
    assert isinstance(binding, dict)
    assert binding["status"] == ExecutionCondition.FAILED.value
    attempt = await harness.stored(mission_keys.attempt_key(ATTEMPT_ID))
    assert attempt["condition"] == ExecutionCondition.FAILED.value


@pytest.mark.anyio
async def test_the_reviewed_settlement_releases_the_ended_executions_lock() -> None:
    """The pair moves, so its lock goes with it — on every settlement row, watching or not."""
    harness = Harness()
    task = await _settle_reviewed(harness, SETTLEMENT_ROWS[2])
    assert task is not None
    assert task["resource_locks"] == []
    assert await harness.absent(LOCK_KEY)


@pytest.mark.anyio
async def test_a_refused_completion_records_the_reviewed_end_below_the_owners_fence() -> None:
    """A pair the step refuses keeps its lifecycle, but the reviewed end is one shared fact.

    The pause is the owner's, so ``lifecycle``, the checkpoint and the lock stay as the owner left
    them, and the revision the owner's next control is planned against does not move — a mirrored
    end that bumped it turned the resume following a pause into ``task revision changed``. What
    the review does prove is that the execution is over, and that proof is recorded on the
    execution column, the binding and the attempt together: recording the attempt alone reads as
    a binding/attempt disagreement (#1519 F7), and leaving it live beside a dispatch the review
    already made final is the ``dispatch_final_attempt_live`` hold consistency reports (#1519
    F8). A status line that proves the same end records itself the same way, at the same revision.
    """
    from ppma.core.mission_control import keys as mission_keys

    harness = Harness()
    task = await _settle_reviewed(harness, SETTLEMENT_ROWS[4])
    assert task is not None
    assert task["lifecycle"] == TaskLifecycle.PAUSED.value, "the pause is not the settlement's"
    assert task["execution"] == ExecutionCondition.STOPPED.value
    binding = task["binding"]
    assert isinstance(binding, dict)
    assert binding["status"] == ExecutionCondition.STOPPED.value
    assert task["task_revision"] == 0, "the fence the owner's next control is planned against"
    assert task.get("checkpoint_ref") is None, "the owner's next attempt decides where it resumes"
    assert not await harness.absent(LOCK_KEY), "the lock is the pause's and the start's to release"
    attempt = await harness.stored(mission_keys.attempt_key(ATTEMPT_ID))
    assert attempt["condition"] == ExecutionCondition.STOPPED.value, "the review ended it"
    staged = await harness.stored("staged_mission_results/" + ATTEMPT_ID)
    assert staged["reviewed"] is True, "the review is archived, not re-applied"


@pytest.mark.anyio
async def test_a_reviewed_attempt_ends_even_when_the_binding_already_moved_on() -> None:
    """The reviewed execution's own record ends, though the task is no longer bound to it.

    A resume can allocate the next attempt between the review's own commit and the settlement.
    Ending nothing would leave the reviewed dispatch final beside an attempt that may still be
    live — the ``dispatch_final_attempt_live`` hold — on the task the resume just started. Only an
    attempt the owner has fenced (an older epoch) is left alone (#1519 F12).
    """
    from ppma.core.mission_control import keys as mission_keys

    harness = Harness()
    task = await _settle_reviewed(harness, SETTLEMENT_ROWS[0], bound_elsewhere=True)
    assert task is not None
    assert task["lifecycle"] == TaskLifecycle.RUNNING.value, "the resumed task is not ours to move"
    assert task["execution"] == ExecutionCondition.RUNNING.value
    binding = task["binding"]
    assert isinstance(binding, dict)
    assert binding["attempt_id"] == SECOND_ATTEMPT_ID, "the resume keeps the binding it published"
    assert task["task_revision"] == 0
    attempt = await harness.stored(mission_keys.attempt_key(ATTEMPT_ID))
    assert attempt["condition"] == ExecutionCondition.STOPPED.value, "the reviewed attempt ended"
    staged = await harness.stored("staged_mission_results/" + ATTEMPT_ID)
    assert staged["reviewed"] is True, "the review is archived, not re-applied"


@pytest.mark.anyio
async def test_a_reviewed_attempt_names_its_own_end_when_the_binding_moved_on() -> None:
    """The attempt write records the reviewed execution's evidence, not the task's (#1519 F14).

    The same race F12 covers can leave a newer execution's condition on ``task.execution`` when
    the settlement of the older, reviewed one runs. Writing that condition onto the reviewed
    attempt falsifies its audit record — a failed execution recorded as a clean stop, or the
    reverse — so the attempt keeps its own proved end, else the one its review proves.
    """
    from ppma.core.mission_control import keys as mission_keys

    row = SettlementRow(
        "a reviewed failure beside a task another attempt later stopped",
        TaskLifecycle.RUNNING,
        ExecutionCondition.STOPPED,
        False,
        TaskLifecycle.RUNNING,
        outcome=DispatchOutcome.FAILED,
    )
    harness = Harness()

    await _settle_reviewed(harness, row, bound_elsewhere=True)

    attempt = await harness.stored(mission_keys.attempt_key(ATTEMPT_ID))
    assert attempt["condition"] == ExecutionCondition.FAILED.value, "the review's own end"
    second = await harness.stored(mission_keys.attempt_key(SECOND_ATTEMPT_ID))
    assert second["condition"] == ExecutionCondition.RUNNING.value, "the next attempt is not ours"
