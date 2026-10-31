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
from tests.core.facade.test_mission_messages import (
    AT,
    ATTEMPT_ID,
    CONTROL_MESSAGE_ID,
    DISPATCH_ID,
    SPACE,
    TASK_ID,
    Harness,
    _control,
    _disposition,
    _lock,
    _message,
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
