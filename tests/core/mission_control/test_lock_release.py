"""A task that can no longer run gives its resource lock back (#1994, handoff §13.3).

A revoke whose peer never confirmed its stop leaves the space-wide ``unknown-resource`` lock
behind. ``_start`` treats any held lock as conflicting with every new task, so one leaked lock
would block every later mission forever — including the mission that would fix it. The lock is
not released on a guess (#1519): a start by a new owner takes a terminal task's lock over, which
is the separate supersede rule in ``operations._lock_block`` and what this checks the start path
applies.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from ppma.common import mission_protocol as wire
from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core import records
from ppma.core.decisions import DispatchRequest
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionResourceLock, MissionTask
from ppma.core.mission_control.operations import (
    MissionBlocked,
    MissionOperation,
    MissionOperations,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.core.mission_control.watch import WatchSpec
from ppma.hyper_agent.ports.harness import Budget
from ppma_contracts.ids import new_ulid
from tests.core.commander import helpers
from tests.core.facade.test_mission_messages import SPACE, Harness

NOW = datetime(2026, 10, 29, 6, 6, tzinfo=UTC)
OLD_TASK = "01M60KR202PSJH1Y4AKXB6CWXJ"


def _queued(dispatch_id: str, *, watch: WatchSpec | None = None) -> MissionWrite:
    """A Core-approved queued dispatch the prepare lane may commission."""
    request = DispatchRequest(
        title="the feature",
        goal="implement the feature the issue asks for",
        completion_criteria=("the change is committed",),
        context=(),
        stop_conditions=("the checkout never arrives",),
        budget=Budget(max_wall_seconds=600),
        watch=watch,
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


def _watch() -> WatchSpec:
    """A bounded continuing watch whose owner entry is active."""
    return WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )


async def _handle_prepare(harness: Harness, dispatch_id: str) -> None:
    """Run the prepare lane for a dispatch already committed as queued."""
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


async def _prepare(harness: Harness) -> str:
    """Prepare a fresh queued dispatch in ``harness`` and return its id."""
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )
    await _handle_prepare(harness, dispatch_id)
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


@pytest.mark.anyio
async def test_a_paused_task_keeps_its_lock_even_after_a_confirmed_stop() -> None:
    """Only a terminal lifecycle releases at start: a paused task may still resume (#1996 F2)."""
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(
                _holder(lifecycle=TaskLifecycle.PAUSED, execution=ExecutionCondition.STOPPED),
                _lock(),
            )
        ),
        trigger="test.seed",
    )
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )

    await _handle_prepare(harness, dispatch_id)

    assert await harness.absent(keys.task_key(dispatch_id)), "a paused holder stops the start"
    held = await harness.stored(records.dispatch_key(dispatch_id))
    assert held["mission_waiting"] is True
    assert held["summary"] == "mission resources are still held by another task"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == OLD_TASK, "a paused task's lock is never taken"


@pytest.mark.anyio
async def test_an_unreadable_owner_record_blocks_instead_of_releasing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A parse failure is not retirement, so it must not grant a fresh start (#1996 F3)."""
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(_lock(),),
            extra=(MissionWrite(keys.task_key(OLD_TASK), {"not": "a task"}),),
        ),
        trigger="test.seed",
    )
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )

    with caplog.at_level(logging.WARNING, logger="ppma.core.mission_control.operations"):
        await _handle_prepare(harness, dispatch_id)

    assert await harness.absent(keys.task_key(dispatch_id)), "an unreadable holder stops the start"
    held = await harness.stored(records.dispatch_key(dispatch_id))
    assert keys.task_key(OLD_TASK) in held["summary"], "the block names the record to repair"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == OLD_TASK, "a parse failure never releases the lock"
    assert any("unreadable mission task" in row.getMessage() for row in caplog.records)


@pytest.mark.anyio
async def test_an_unreadable_lock_record_blocks_the_start_cleanly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A corrupt lock record must block, not abort, the start path (#1996 F4)."""
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(MissionWrite(keys.lock_key("github:jianyu010/ppma"), {"not": "a lock"}),)
        ),
        trigger="test.seed",
    )
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )

    with caplog.at_level(logging.WARNING, logger="ppma.core.mission_control.operations"):
        await _handle_prepare(harness, dispatch_id)

    assert await harness.absent(keys.task_key(dispatch_id)), "a corrupt lock blocks the start"
    held = await harness.stored(records.dispatch_key(dispatch_id))
    assert held["mission_waiting"] is True
    assert keys.lock_key("github:jianyu010/ppma") in held["summary"], "the block names the record"
    assert any("unreadable mission lock" in row.getMessage() for row in caplog.records)


@pytest.mark.anyio
async def test_an_unreadable_attempt_record_blocks_instead_of_refusing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A corrupt attempt record must not permanently refuse a dispatch (#1996 F6)."""
    harness = Harness()
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(extra=(MissionWrite(keys.attempt_key(OLD_TASK), {"not": "an attempt"}),)),
        trigger="test.seed",
    )
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )

    with caplog.at_level(logging.WARNING, logger="ppma.core.mission_control.operations"):
        await _handle_prepare(harness, dispatch_id)

    assert await harness.absent(keys.task_key(dispatch_id)), "a corrupt attempt blocks the start"
    held = await harness.stored(records.dispatch_key(dispatch_id))
    assert held["status"] == "queued", "the dispatch waits instead of being refused"
    assert held["mission_waiting"] is True
    assert keys.attempt_key(OLD_TASK) in held["summary"], "the block names the record to repair"
    assert any("unreadable mission attempt" in row.getMessage() for row in caplog.records)


@pytest.mark.anyio
async def test_an_unreadable_grant_blocks_the_start(caplog: pytest.LogCaptureFixture) -> None:
    """A grant the Core cannot read must stop the launch, not fail the operation (#1996 F6)."""
    harness = Harness()
    scope_id = "01M60KR202PSJH1Y4AKXB6CWXK"
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(extra=(MissionWrite(keys.scope_key(scope_id), {"not": "a grant"}),)),
        trigger="test.seed",
    )
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )
    task = _holder(lifecycle=TaskLifecycle.PAUSED, scope_ids=(scope_id,))

    with (
        caplog.at_level(logging.WARNING, logger="ppma.core.mission_control.operations"),
        pytest.raises(MissionBlocked) as blocked,
    ):
        await operations._start(SPACE, task, wire.ControlOperation.RESUME, new_ulid(), extra=())

    assert keys.scope_key(scope_id) in str(blocked.value), "the block names the record to repair"
    assert any("unreadable mission grant" in row.getMessage() for row in caplog.records)


@pytest.mark.anyio
async def test_a_dispatch_that_starts_after_blocking_clears_its_waiting_flag() -> None:
    """A started dispatch is no longer waiting, so status stops reporting it blocked (#1996 F7)."""
    harness = Harness()
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )
    key = records.dispatch_key(dispatch_id)
    queued = await harness.stored(key)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    key,
                    {
                        **queued,
                        "mission_waiting": True,
                        "summary": "mission resources are still held by another task",
                    },
                ),
            )
        ),
        trigger="test.seed",
    )

    await _handle_prepare(harness, dispatch_id)

    assert not await harness.absent(keys.task_key(dispatch_id)), "the mission starts anyway"
    started = await harness.stored(key)
    assert started["mission_task_id"] == dispatch_id
    assert started["mission_waiting"] is False, "a started dispatch is not waiting"
    assert started["summary"] is None, "the stale block reason is cleared"


@pytest.mark.anyio
async def test_a_resumed_dispatch_carries_no_stale_waiting_state() -> None:
    """A resume start clears the waiting state it copies from the source dispatch (#1996 F8)."""
    harness = Harness()
    task_id = "01M60KR202PSJH1Y4AKXB6CWXM"
    source_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(source_id),)), trigger="test.seed"
    )
    source_key = records.dispatch_key(source_id)
    queued = await harness.stored(source_key)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(
                _holder(
                    task_id=task_id,
                    lifecycle=TaskLifecycle.PAUSED,
                    source_dispatch_id=source_id,
                ),
            ),
            extra=(
                MissionWrite(
                    source_key,
                    {
                        **queued,
                        "mission_waiting": True,
                        "summary": "mission resources are still held by another task",
                    },
                ),
            ),
        ),
        trigger="test.seed",
    )
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )

    await operations.handle(SPACE, MissionOperation(kind="mission.resume", task_id=task_id))

    resumed = [
        record
        for record in await harness.state.list(SPACE, prefix="dispatches/")
        if record.key != source_key
    ]
    assert len(resumed) == 1, "the resume queued exactly one dispatch"
    assert resumed[0].value["mission_task_id"] == task_id
    assert resumed[0].value["mission_waiting"] is False, "the resumed dispatch is not waiting"
    assert resumed[0].value["summary"] is None, "no stale block reason survives the resume"


@pytest.mark.anyio
async def test_a_watch_launch_keeps_the_release_in_the_merged_commit() -> None:
    """The continuing-watch prepare merge must not drop the released keys (#1996 F1)."""
    harness = Harness()
    dispatch_id = new_ulid()
    owner = helpers.entry("situation", until=NOW + timedelta(days=30))
    held = MissionResourceLock(
        canonical_key="github:jianyu010/ppma",
        task_id=OLD_TASK,
        owner_epoch=1,
        acquired_at=NOW,
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(_holder(), held),
            extra=(
                MissionWrite("surface/entries/situation", owner.model_dump(mode="json")),
                _queued(dispatch_id, watch=_watch()),
            ),
        ),
        trigger="test.seed",
    )

    await _handle_prepare(harness, dispatch_id)

    assert not await harness.absent(keys.task_key(dispatch_id)), "the watch mission started"
    assert await harness.absent(keys.lock_key("github:jianyu010/ppma")), "the stale key is gone"
    lock = await harness.stored(keys.lock_key(keys.UNKNOWN_RESOURCE))
    assert lock["task_id"] == dispatch_id, "the new task's own lock survives the commit"
