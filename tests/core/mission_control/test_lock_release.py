"""A task that can no longer run gives its resource lock back (#1994, handoff §13.3).

A revoke whose peer never confirmed its stop leaves the space-wide ``unknown-resource`` lock
behind. ``_start`` treats any held lock as conflicting with every new task, so one leaked lock
would block every later mission forever — including the mission that would fix it. The rule in
:func:`locks.release_allowed` already says a terminal lifecycle may release; this checks the start
path applies it.
"""

from datetime import UTC, datetime

import pytest

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core import records
from ppma.core.decisions import DispatchRequest
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionResourceLock, MissionTask
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.hyper_agent.ports.harness import Budget
from ppma_contracts.ids import new_ulid
from tests.core.facade.test_mission_messages import SPACE, Harness

NOW = datetime(2026, 10, 29, 6, 6, tzinfo=UTC)
OLD_TASK = "01M60KR202PSJH1Y4AKXB6CWXJ"


def _queued(dispatch_id: str) -> MissionWrite:
    """A Core-approved queued dispatch the prepare lane may commission."""
    request = DispatchRequest(
        title="the feature",
        goal="implement the feature the issue asks for",
        completion_criteria=("the change is committed",),
        context=(),
        stop_conditions=("the checkout never arrives",),
        budget=Budget(max_wall_seconds=600),
    )
    return MissionWrite(
        records.dispatch_key(dispatch_id),
        {
            "title": "the feature",
            "status": "queued",
            "decision_id": "decision-1",
            "requested_by": "ppma",
            "correlation_id": None,
            "progress": None,
            "summary": None,
            "created_at": NOW.isoformat(),
            **records.dispatch_request_fields(request),
            "attempt": 0,
        },
    )


def _lock(holder: str = OLD_TASK) -> MissionResourceLock:
    """The space-wide lock an unresolvable resource takes."""
    return MissionResourceLock(
        canonical_key=keys.UNKNOWN_RESOURCE,
        task_id=holder,
        owner_epoch=1,
        acquired_at=NOW,
    )


def _holder(task_id: str = OLD_TASK, **overrides: object) -> MissionTask:
    """A task that took the lock before; by default the revoked one this bug was found on."""
    fields: dict[str, object] = {
        "task_id": task_id,
        "space": SPACE,
        "work_key": "code://github/Jianyu010/PPMA/issues/1862",
        "worker_key": "code://github/Jianyu010/PPMA/issues/1862",
        "partition": "code://github/Jianyu010/PPMA/issues/1862",
        "task_revision": 2,
        "owner_epoch": 2,
        "lifecycle": TaskLifecycle.REVOKED,
        "execution": ExecutionCondition.UNKNOWN,
        "created_at": NOW,
        "updated_at": NOW,
    }
    fields.update(overrides)
    return MissionTask(**fields)


async def _prepare(harness: Harness) -> str:
    """Prepare a fresh queued dispatch in ``harness`` and return its id."""
    dispatch_id = new_ulid()
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )
    await operations.handle(
        SPACE,
        MissionOperation(kind="mission.prepare", task_id=dispatch_id, dispatch_id=dispatch_id),
    )
    return dispatch_id


@pytest.mark.anyio
async def test_a_revoked_task_that_never_confirmed_its_stop_releases_the_lock() -> None:
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(_holder(), _lock())), trigger="test.seed"
    )

    dispatch_id = await _prepare(harness)

    assert not await harness.absent(keys.task_key(dispatch_id)), "the new mission started"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == dispatch_id, "the new task holds the lock, not the revoked one"


@pytest.mark.anyio
async def test_an_orphaned_lock_record_does_not_block_a_new_task() -> None:
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(_lock(),)), trigger="test.seed"
    )

    dispatch_id = await _prepare(harness)

    assert not await harness.absent(keys.task_key(dispatch_id))
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == dispatch_id


@pytest.mark.anyio
async def test_a_release_beside_the_new_lock_is_a_deletion_of_another_key_only() -> None:
    harness = Harness()
    held = MissionResourceLock(
        canonical_key="github:jianyu010/ppma",
        task_id=OLD_TASK,
        owner_epoch=1,
        acquired_at=NOW,
    )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(_holder(), held)), trigger="test.seed"
    )

    dispatch_id = await _prepare(harness)

    assert await harness.absent(keys.lock_key("github:jianyu010/ppma")), "the stale key is gone"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == dispatch_id, "the new task's own lock survives the commit"


@pytest.mark.anyio
async def test_a_live_task_keeps_its_lock_and_still_blocks_a_start() -> None:
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(
                _holder(lifecycle=TaskLifecycle.RUNNING, execution=ExecutionCondition.RUNNING),
                _lock(),
            )
        ),
        trigger="test.seed",
    )
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(records=(), extra=(_queued(dispatch_id),)),
        trigger="test.seed",
    )
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )

    await operations.handle(
        SPACE,
        MissionOperation(kind="mission.prepare", task_id=dispatch_id, dispatch_id=dispatch_id),
    )

    assert await harness.absent(keys.task_key(dispatch_id)), "a live holder stops the start"
    held = await harness.stored(records.dispatch_key(dispatch_id))
    assert held["mission_waiting"] is True
    assert held["summary"] == "mission resources are still held by another task"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == OLD_TASK, "a live task's lock is never taken"
