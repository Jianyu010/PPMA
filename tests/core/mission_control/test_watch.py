"""Core-owned adaptive watch bounds, independent of any domain or fixed duration (#170)."""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from ppma.core.mission_control.watch import WatchSpec

if TYPE_CHECKING:
    from ppma.core.mission_control.plan import MissionWrite
    from tests.core.facade.test_mission_messages import Harness

NOW = datetime(2026, 10, 27, tzinfo=UTC)


def test_watch_has_explicit_model_selected_bounds() -> None:
    spec = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=5),
            "review_at": NOW + timedelta(days=3),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    assert spec.review_at < spec.until
    with pytest.raises(ValidationError):
        WatchSpec.model_validate({**spec.model_dump(), "review_at": spec.until + timedelta(days=1)})


@pytest.mark.parametrize("clause", [{}, {"app": "notes"}, {"event_type": "notes.page_saved"}])
def test_watch_cannot_grant_an_unbounded_subscription(clause: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        WatchSpec.model_validate(
            {
                "owner_entry": "situation",
                "until": NOW + timedelta(days=5),
                "review_at": NOW + timedelta(days=3),
                "matcher": {"clauses": [clause]},
            }
        )


@pytest.mark.anyio
async def test_due_review_is_durable_once_and_expiry_withdraws_authorization() -> None:
    """A simulated clock advances to model-chosen dates, with no sleep or medical rule."""
    from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import SPACE, TASK_ID, Harness

    harness = Harness()
    watch = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    task = await harness.task(
        watch=watch, lifecycle=TaskLifecycle.WAITING, execution=ExecutionCondition.STOPPED
    )
    await harness.seed(task)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
        ),
        trigger="test.seed",
    )
    instant = NOW
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: instant,
    )
    poll = MissionOperation(kind="mission.watch_poll", task_id="all")
    await operations.handle(SPACE, poll)
    assert not await harness.state.list(SPACE, prefix="surface/wake/")
    instant = watch.review_at
    await operations.handle(SPACE, poll)
    wakes = await harness.state.list(SPACE, prefix="surface/wake/")
    assert len(wakes) == 1
    assert wakes[0].value["kinds"] == ["mission_watch"]
    await operations.handle(SPACE, poll)
    assert len(await harness.state.list(SPACE, prefix="surface/wake/")) == 1
    instant = watch.until
    await operations.handle(SPACE, poll)
    ended = await harness.stored("mission_tasks/" + TASK_ID)
    assert ended["lifecycle"] == "revoked"
    assert ended["execution"] == "stopped"


@pytest.mark.anyio
async def test_watch_changes_refuse_stale_authority_and_unconfirmed_execution() -> None:
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from tests.core.facade.test_mission_messages import SPACE, TASK_ID, Harness

    harness = Harness()
    watch = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    task = await harness.task(watch=watch)
    await harness.seed(task)
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )
    command = MissionOperation(
        kind="mission.continue",
        task_id=TASK_ID,
        expected_revision=0,
        expected_epoch=0,
        review_at=watch.review_at,
        reason="new evidence",
    )
    with pytest.raises(ValueError, match="reviewed, stopped"):
        await operations.plan_control(SPACE, command)
    with pytest.raises(ValueError, match="revision changed"):
        await operations.plan_control(SPACE, command.model_copy(update={"expected_revision": 999}))
    with pytest.raises(ValueError, match="owner changed"):
        await operations.plan_control(SPACE, command.model_copy(update={"expected_epoch": 999}))
    assert not await harness.state.list(SPACE, prefix="mission_outbox/")


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["mission.extend", "mission.continue", "mission.claim"])
async def test_retired_owner_is_refused_before_periodic_revocation(kind: str) -> None:
    """Owner retirement wins even if the Host's next mechanical drain has not run yet."""
    from ppma.common.mission_protocol import ExecutionBinding, ExecutionCondition, TaskLifecycle
    from ppma.core import records
    from ppma.core.decisions import DispatchRequest
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.surface.entry import Lifecycle
    from ppma.hyper_agent.ports.harness import Budget
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import (
        ATTEMPT_ID,
        DISPATCH_ID,
        SPACE,
        TASK_ID,
        Harness,
    )

    harness = Harness()
    watch = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    task = await harness.task(
        watch=watch,
        source_dispatch_id=DISPATCH_ID,
        lifecycle=TaskLifecycle.RUNNING if kind == "mission.claim" else TaskLifecycle.WAITING,
        execution=ExecutionCondition.STARTING
        if kind == "mission.claim"
        else ExecutionCondition.STOPPED,
        binding=ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=ExecutionCondition.STARTING,
            status_sequence=0,
            start_revision=0,
        )
        if kind == "mission.claim"
        else None,
    )
    if kind == "mission.claim":
        attempt = await harness.attempt(condition=ExecutionCondition.STARTING, status_sequence=0)
        await harness.seed(task, attempt)
    else:
        await harness.seed(task)
    owner = helpers.entry("situation").model_copy(update={"lifecycle": Lifecycle(state="retired")})
    request = DispatchRequest(
        title="watch",
        goal="watch",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        watch=watch,
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite("surface/entries/situation", owner.model_dump(mode="json")),
                MissionWrite(
                    records.dispatch_key(DISPATCH_ID), records.dispatch_request_fields(request)
                ),
            )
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
    operation = MissionOperation(
        kind=kind,
        task_id=TASK_ID,
        expected_revision=0,
        expected_epoch=0,
        review_at=watch.review_at,
        reason="review",
        dispatch_id=DISPATCH_ID if kind == "mission.claim" else None,
        attempt_id=ATTEMPT_ID if kind == "mission.claim" else None,
    )
    with pytest.raises(ValueError, match="watch owner"):
        await operations.handle(SPACE, operation)
    assert not await harness.state.list(SPACE, prefix="mission_outbox/")


@pytest.mark.anyio
async def test_continuing_watch_receipt_reports_the_committed_revision() -> None:
    """A reviewed cycle that keeps the task reports the revision it actually advanced (#170 F1)."""
    from dataclasses import asdict

    from ppma.common import mission_protocol as wire
    from ppma.core import records
    from ppma.core.mission_control.models import MissionReceipt, MissionTask
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.settlement import settle_result
    from ppma_contracts.ids import new_ulid
    from tests.core.facade.test_mission_messages import (
        AT,
        ATTEMPT_ID,
        DISPATCH_ID,
        SPACE,
        TASK_ID,
        Harness,
    )
    from tests.core.workers import helpers

    harness = Harness()
    watch = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    task = await harness.task(
        watch=watch,
        lifecycle=wire.TaskLifecycle.RUNNING,
        execution=wire.ExecutionCondition.RUNNING,
        binding=wire.ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=wire.ExecutionCondition.RUNNING,
            status_sequence=1,
            start_revision=0,
        ),
        source_dispatch_id=DISPATCH_ID,
    )
    attempt = await harness.attempt(condition=wire.ExecutionCondition.RUNNING)
    message_id = new_ulid()
    receipt = MissionReceipt(
        sender_key="task:" + TASK_ID,
        message_id=message_id,
        payload_type="dispatch.result",
        body_hash="0" * 64,
        receipt=wire.SubmitReceipt(message_id=message_id, status=wire.SubmitStatus.RECORDED),
        recorded_at=AT,
    )
    await harness.seed(task, attempt, receipt)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "staged_mission_results/" + ATTEMPT_ID,
                    {"result": asdict(helpers.result(DISPATCH_ID)), "reviewed": False},
                ),
                MissionWrite(records.dispatch_key(DISPATCH_ID), {"status": "completed"}),
            )
        ),
        trigger="test.seed",
    )

    commit = await settle_result(harness.state, SPACE, task, ATTEMPT_ID, message_id, now=NOW)

    assert commit is not None
    updated = next(record for record in commit.records if isinstance(record, MissionTask))
    settled = next(record for record in commit.records if isinstance(record, MissionReceipt))
    assert updated.lifecycle is wire.TaskLifecycle.WAITING
    assert updated.task_revision == task.task_revision + 1
    assert settled.receipt.task_revision == updated.task_revision


async def _settle_a_reviewed_waiting_cycle(
    *, checkpoint_ref: str | None, held_lock: bool = False
) -> tuple[Any, Any, Any, Any]:
    """Settle one reviewed result on a task a status line already left waiting/stopped.

    Returns the task the settlement was given, the task record it wrote, the receipt it settled
    and the harness, so a test can compare the revision the receipt reports with the one
    committed and check what happened to a lock record.
    """
    from dataclasses import asdict

    from ppma.common import mission_protocol as wire
    from ppma.core import records
    from ppma.core.mission_control.models import MissionReceipt, MissionTask
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.settlement import settle_result
    from ppma_contracts.ids import new_ulid
    from tests.core.facade.test_mission_messages import (
        AT,
        ATTEMPT_ID,
        DISPATCH_ID,
        SPACE,
        TASK_ID,
        Harness,
        _lock,
    )
    from tests.core.workers import helpers

    harness = Harness()
    watch = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )
    # A status line already proved this execution ended, so the pair the review settles is
    # ``waiting``/``stopped`` and only the completion report is left to record.
    locks = ("code:repo/A:pr/1",) if held_lock else ()
    task = await harness.task(
        watch=watch,
        lifecycle=wire.TaskLifecycle.WAITING,
        execution=wire.ExecutionCondition.STOPPED,
        checkpoint_ref=checkpoint_ref,
        resource_locks=locks,
        binding=wire.ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=wire.ExecutionCondition.STOPPED,
            status_sequence=1,
            start_revision=0,
        ),
        source_dispatch_id=DISPATCH_ID,
    )
    message_id = new_ulid()
    receipt = MissionReceipt(
        sender_key="task:" + TASK_ID,
        message_id=message_id,
        payload_type="dispatch.result",
        body_hash="0" * 64,
        receipt=wire.SubmitReceipt(message_id=message_id, status=wire.SubmitStatus.RECORDED),
        recorded_at=AT,
    )
    await harness.seed(
        task,
        await harness.attempt(condition=wire.ExecutionCondition.STOPPED),
        receipt,
        *(_lock(TASK_ID) for _ in range(int(held_lock))),
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "staged_mission_results/" + ATTEMPT_ID,
                    {"result": asdict(helpers.result(DISPATCH_ID)), "reviewed": False},
                ),
                MissionWrite(records.dispatch_key(DISPATCH_ID), {"status": "completed"}),
            )
        ),
        trigger="test.seed",
    )

    commit = await settle_result(harness.state, SPACE, task, ATTEMPT_ID, message_id, now=NOW)

    assert commit is not None
    updated = next(record for record in commit.records if isinstance(record, MissionTask))
    settled = next(record for record in commit.records if isinstance(record, MissionReceipt))
    return task, updated, settled, commit


@pytest.mark.anyio
async def test_a_reviewed_cycle_that_moves_nothing_keeps_the_revision() -> None:
    """A pair that already reads waiting/stopped is not advanced again by its review (#1519)."""
    from ppma.common import mission_protocol as wire
    from tests.core.facade.test_mission_messages import ATTEMPT_ID

    task, updated, settled, _ = await _settle_a_reviewed_waiting_cycle(
        checkpoint_ref="staged_mission_results/" + ATTEMPT_ID
    )
    assert updated.lifecycle is wire.TaskLifecycle.WAITING
    assert updated.execution is wire.ExecutionCondition.STOPPED
    assert updated.task_revision == task.task_revision
    assert settled.receipt.task_revision == task.task_revision


@pytest.mark.anyio
async def test_a_reviewed_cycle_that_records_a_checkpoint_moves_the_revision() -> None:
    """Recording the settled checkpoint is a change the revision fence has to report (#1519).

    ``task_revision`` is what an owner control or a decision request is checked against, so a
    settlement that rewrites the record at the same revision lets a request planned before it
    look current and act on a task it never saw.
    """
    from ppma.common import mission_protocol as wire
    from tests.core.facade.test_mission_messages import ATTEMPT_ID

    task, updated, settled, _ = await _settle_a_reviewed_waiting_cycle(checkpoint_ref=None)
    assert updated.lifecycle is wire.TaskLifecycle.WAITING
    assert updated.checkpoint_ref == "staged_mission_results/" + ATTEMPT_ID
    assert updated.task_revision == task.task_revision + 1
    assert settled.receipt.task_revision == updated.task_revision


@pytest.mark.anyio
async def test_a_reviewed_cycle_that_only_releases_a_lock_moves_the_revision() -> None:
    """Dropping the task's locks rewrites the record, so the fence has to move with it (#1519).

    A status line proves the end without releasing anything, so the task can still hold a lock
    when its review settles. Clearing that list is a change like any other: a control planned at
    the old revision must not look current afterwards.
    """
    from ppma.common import mission_protocol as wire
    from ppma.core.mission_control import keys as mission_keys
    from tests.core.facade.test_mission_messages import ATTEMPT_ID

    task, updated, settled, commit = await _settle_a_reviewed_waiting_cycle(
        checkpoint_ref="staged_mission_results/" + ATTEMPT_ID, held_lock=True
    )
    assert updated.lifecycle is wire.TaskLifecycle.WAITING
    assert updated.task_revision == task.task_revision + 1
    assert settled.receipt.task_revision == updated.task_revision
    assert updated.resource_locks == ()
    assert mission_keys.lock_key("thesis") in commit.deletes


@pytest.mark.anyio
async def test_extend_moves_only_the_watchs_own_grant_and_route() -> None:
    """Extending a watch never widens an owner grant it did not create (#170 F2)."""
    from ppma.common import mission_protocol as wire
    from ppma.core.mission_control.models import MissionRoute, MissionScope
    from ppma.core.mission_control.watch_plans import reschedule
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    matcher = WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    ).matcher
    task = await harness.task(
        watch=WatchSpec.model_validate(
            {
                "owner_entry": "situation",
                "until": NOW + timedelta(days=8),
                "review_at": NOW + timedelta(days=2),
                "matcher": matcher.model_dump(mode="json"),
            }
        ),
        watch_scope_id="watch-scope",
        watch_route_id="watch-route",
        scope_ids=("watch-scope", "owner-scope"),
        lifecycle=wire.TaskLifecycle.WAITING,
        execution=wire.ExecutionCondition.STOPPED,
    )
    watch_scope = MissionScope(
        scope_id="watch-scope",
        task_id=TASK_ID,
        owner_epoch=0,
        matcher=matcher,
        expires_at=NOW + timedelta(days=8),
        granted_decision_id="decision-1",
        created_at=AT,
    )
    owner_scope = MissionScope(
        scope_id="owner-scope",
        task_id=TASK_ID,
        owner_epoch=0,
        matcher=matcher,
        expires_at=NOW + timedelta(days=3),
        granted_decision_id="owner:grant",
        created_at=AT,
    )
    watch_route = MissionRoute(
        route_id="watch-route",
        task_id=TASK_ID,
        scope_id="watch-scope",
        owner_epoch=0,
        route_revision=0,
        matcher=matcher,
        reason="Core-approved continuing watch",
        about=("situation",),
        state=wire.RouteState.INSTALLED,
        start_sequence=0,
        expires_at=NOW + timedelta(days=8),
        installed_at=AT,
        created_at=AT,
    )
    owner_route = MissionRoute(
        route_id="owner-route",
        task_id=TASK_ID,
        scope_id="owner-scope",
        owner_epoch=0,
        route_revision=0,
        matcher=matcher,
        reason="owner grant",
        state=wire.RouteState.INSTALLED,
        start_sequence=0,
        expires_at=NOW + timedelta(days=3),
        installed_at=AT,
        created_at=AT,
    )
    await harness.seed(task, watch_scope, owner_scope, watch_route, owner_route)
    assert task.watch is not None
    extended = task.watch.model_copy(
        update={"until": NOW + timedelta(days=12), "review_at": NOW + timedelta(days=9)}
    )

    commit = await reschedule(harness.state, SPACE, task, extended, now=NOW)

    by_id = {
        record.scope_id: record for record in commit.records if isinstance(record, MissionScope)
    }
    routes = {
        record.route_id: record for record in commit.records if isinstance(record, MissionRoute)
    }
    assert by_id["watch-scope"].expires_at == extended.until
    assert "owner-scope" not in by_id
    assert routes["watch-route"].expires_at == extended.until
    assert "owner-route" not in routes


@pytest.mark.anyio
async def test_ingested_sequence_waits_for_a_lower_uncommitted_input() -> None:
    """A lower ledger sequence that commits later must not be skipped forever (#170 F4)."""
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import ingested_sequence
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    task = await harness.task(watch_notified_sequence=5)
    lower = MissionInput(
        task_id=TASK_ID, event_id="lower", ledger_seq=6, registered_at=AT, updated_at=AT
    )
    higher = MissionInput(
        task_id=TASK_ID, event_id="higher", ledger_seq=7, registered_at=AT, updated_at=AT
    )
    progress = {
        "event_id": "higher",
        "at": AT.isoformat(),
        "ingestion": {"status": "committed"},
    }
    await harness.seed(task, lower, higher)

    async def commit_progress(event_id: str) -> None:
        body = dict(progress, event_id=event_id)
        await harness.committer.commit_mission(
            SPACE,
            MissionCommit(extra=(MissionWrite(progress_key(event_id), body),)),
            trigger="test.progress",
        )

    await commit_progress("higher")
    assert await ingested_sequence(harness.state, SPACE, task) == 5

    await commit_progress("lower")
    assert await ingested_sequence(harness.state, SPACE, task) == 7


@pytest.mark.anyio
async def test_resume_keeps_a_spec_deadline_beyond_the_original_request() -> None:
    """A spec update's later deadline is not capped by the original dispatch (#170 F3)."""
    from ppma.common import mission_protocol as wire
    from ppma.core import records
    from ppma.core.decisions import DispatchRequest
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.hyper_agent.ports.harness import Budget
    from tests.core.facade.test_mission_messages import DISPATCH_ID, SPACE, TASK_ID, Harness

    harness = Harness()
    spec_deadline = NOW + timedelta(days=1)
    request = DispatchRequest(
        title="one-shot",
        goal="finish the brief",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        deadline=NOW + timedelta(hours=1),
    )
    task = await harness.task(
        lifecycle=wire.TaskLifecycle.PAUSED,
        execution=wire.ExecutionCondition.STOPPED,
        source_dispatch_id=DISPATCH_ID,
        next_spec=wire.TaskSpecUpdate(deadline_at=spec_deadline),
    )
    await harness.seed(task)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    records.dispatch_key(DISPATCH_ID),
                    records.dispatch_request_fields(request),
                ),
            )
        ),
        trigger="test.seed",
    )
    instant = NOW + timedelta(hours=2)
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: instant,
    )

    commit = await operations.plan_control(
        SPACE,
        MissionOperation(
            kind="mission.resume", task_id=TASK_ID, expected_revision=0, expected_epoch=0
        ),
    )

    assert commit is not None
    dispatch = next(write for write in commit.extra if write.key.startswith("dispatches/"))
    assert dispatch.value is not None
    assert dispatch.value["deadline"] == spec_deadline.isoformat()


@pytest.mark.anyio
async def test_one_poll_settles_every_due_watch() -> None:
    """A due review for one watch must not block another watch behind it (#170 F8)."""
    from ppma.common import mission_protocol as wire
    from ppma.core.mission_control.models import MissionTask
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import SPACE, Harness

    harness = Harness()
    watches = [
        WatchSpec.model_validate(
            {
                "owner_entry": "situation",
                "until": NOW + timedelta(days=8),
                "review_at": NOW,
                "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
            }
        )
        for _ in range(2)
    ]
    tasks = [
        await harness.task(
            task_id=task_id,
            watch=watch,
            lifecycle=wire.TaskLifecycle.WAITING,
            execution=wire.ExecutionCondition.STOPPED,
        )
        for task_id, watch in zip(("task-a", "task-b"), watches, strict=True)
    ]
    await harness.seed(*tasks)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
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

    handled = await operations.handle(
        SPACE, MissionOperation(kind="mission.watch_poll", task_id="all")
    )
    assert handled.mission_work is False

    wakes = await harness.state.list(SPACE, prefix="surface/wake/")
    assert len(wakes) == 2
    notified = [
        MissionTask.model_validate(row.value).task_id
        for row in await harness.state.list(SPACE, prefix="mission_tasks/")
        if row.value.get("watch_notified_revision") is not None
    ]
    assert sorted(notified) == ["task-a", "task-b"]


def test_finish_claim_words_do_not_drop_an_unrelated_notice() -> None:
    """``end`` without ``finish`` is ordinary prose, not a claim about the watch (#170 F6)."""
    from types import SimpleNamespace
    from typing import Any, cast

    from ppma.core.commander.assemble import _claims_control
    from ppma.core.commander.mission_ops import MissionCommand
    from ppma.core.records import INBOX_APP
    from ppma_contracts.standard import UI_NOTIFY

    command = MissionCommand(op="finish", task_id="task-1", task_revision=0, owner_epoch=0)
    view = cast(Any, SimpleNamespace(manifests={}, space="me", missions=SimpleNamespace(tasks=())))

    def notice(body: str) -> Any:
        return SimpleNamespace(
            type=UI_NOTIFY,
            target=INBOX_APP,
            args={"title": "About the sale", "body": body},
            about=(),
            premises=(),
        )

    assert not _claims_control(notice("the sale ends Friday"), command, view)
    assert _claims_control(notice("finished the watch"), command, view)


def test_a_terminal_watch_no_longer_needs_the_poll() -> None:
    """A retained watch record on a finished task must not keep the drain awake (#170 F7)."""
    from typing import Any

    from ppma.runtime.mission_host import watches_need_poll
    from ppma.storage.ports.read import CommitProvenance, StateRecord

    def row(*, watch: bool, lifecycle: str) -> StateRecord:
        value: dict[str, Any] = {"lifecycle": lifecycle}
        if watch:
            value["watch"] = {"until": "x"}
        return StateRecord(
            space="me",
            key="mission_tasks/task",
            value=value,
            version=1,
            updated_at=NOW,
            provenance=CommitProvenance(
                actor="test", trigger="test.row", decision_id=None, basis=(), at=NOW
            ),
        )

    assert not watches_need_poll(
        [
            row(watch=True, lifecycle="revoked"),
            row(watch=True, lifecycle="completed"),
            row(watch=True, lifecycle="failed"),
        ]
    )
    assert watches_need_poll([row(watch=True, lifecycle="waiting")])
    assert not watches_need_poll([row(watch=False, lifecycle="waiting")])


def _spec(*, until: datetime | None = None, **matcher: object) -> WatchSpec:
    lifetime = until or NOW + timedelta(days=8)
    return WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": lifetime,
            "review_at": min(NOW + timedelta(days=2), lifetime - timedelta(hours=1)),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}], **matcher},
        }
    )


def _queued(
    watch: WatchSpec, *, dispatch_id: str, decision_id: str = "decision-1"
) -> "MissionWrite":
    """A Core-approved queued dispatch whose envelope carries ``watch``."""
    from ppma.core import records
    from ppma.core.decisions import DispatchRequest
    from ppma.core.mission_control.plan import MissionWrite
    from ppma.hyper_agent.ports.harness import Budget

    request = DispatchRequest(
        title="watch",
        goal="watch the note",
        completion_criteria=("review the change",),
        context=(),
        stop_conditions=("the watch expires",),
        budget=Budget(max_wall_seconds=60),
        watch=watch,
    )
    return MissionWrite(
        records.dispatch_key(dispatch_id),
        {
            "title": "watch",
            "status": "queued",
            "decision_id": decision_id,
            "requested_by": "owner",
            "correlation_id": "correlation",
            "progress": None,
            "summary": "",
            "created_at": NOW.isoformat(),
            **records.dispatch_request_fields(request),
            "attempt": 0,
        },
    )


async def _prepare(harness: "Harness", dispatch_id: str) -> None:
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from tests.core.facade.test_mission_messages import SPACE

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


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        ("expired", "expired before launch"),
        ("unowned", "watch owner is unavailable"),
        ("duplicate", "already owns a live watch"),
    ],
)
async def test_a_watch_launch_refusal_closes_the_dispatch_instead_of_failing_the_poll(
    refusal: str, reason: str
) -> None:
    """A permanent refusal is a failed dispatch, so the Host's poll carries on (#170 F10/F13)."""
    from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
    from ppma.core.mission_control.plan import MissionCommit
    from ppma_contracts.ids import new_ulid
    from tests.core.facade.test_mission_messages import SPACE, Harness

    harness = Harness()
    dispatch_id = new_ulid()
    watch = _spec(until=NOW - timedelta(hours=1) if refusal == "expired" else None)
    extra = [_queued(watch, dispatch_id=dispatch_id)]
    if refusal == "duplicate":
        await harness.seed(
            await harness.task(
                task_id="live-task",
                watch=_spec(),
                lifecycle=TaskLifecycle.WAITING,
                execution=ExecutionCondition.STOPPED,
            )
        )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=tuple(extra)), trigger="test.seed"
    )

    await _prepare(harness, dispatch_id)

    dispatch = await harness.stored(f"dispatches/{dispatch_id}")
    assert dispatch["status"] == "failed"
    assert dispatch["mission_waiting"] is False
    assert reason in dispatch["summary"]
    assert await harness.absent(f"mission_tasks/{dispatch_id}")


@pytest.mark.anyio
async def test_a_poll_probes_a_bounded_prefix_of_open_inputs() -> None:
    """Many open inputs must not mean thousands of state reads per watch per poll (#170 F16)."""
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import INPUT_SCAN, ingested_sequence
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    task = await harness.task(watch_notified_sequence=0)
    inputs = [
        MissionInput(
            task_id=TASK_ID,
            event_id=f"event-{seq}",
            ledger_seq=seq,
            registered_at=AT,
            updated_at=AT,
        )
        for seq in range(1, INPUT_SCAN + 6)
    ]
    await harness.seed(task, *inputs)
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=tuple(
                MissionWrite(
                    progress_key(item.event_id),
                    {
                        "event_id": item.event_id,
                        "at": AT.isoformat(),
                        "ingestion": {"status": "committed"},
                    },
                )
                for item in inputs
            )
        ),
        trigger="test.progress",
    )

    assert await ingested_sequence(harness.state, SPACE, task) == INPUT_SCAN
    advanced = task.model_copy(update={"watch_notified_sequence": INPUT_SCAN})
    assert await ingested_sequence(harness.state, SPACE, advanced) == INPUT_SCAN + 5


def test_an_exclusion_still_counts_against_the_pattern_bound() -> None:
    """``except_`` authorizes patterns too, so it shares the sixteen-pattern bound (#170 F14)."""
    clause = {"app": "notes", "event_type": "notes.page_saved"}
    assert _spec(clauses=[clause] * 16)
    with pytest.raises(ValidationError, match="sixteen"):
        _spec(clauses=[clause] * 17)
    with pytest.raises(ValidationError, match="sixteen"):
        _spec(clauses=[clause] * 16, except_=[clause])


def _assemble_watch(*, unplaced: bool, except_app: str = "notes") -> Any:
    """Assemble one watched dispatch over a space whose owner entry may be unplaced."""
    from datetime import timedelta

    from ppma.core.asking import Cost
    from ppma.core.commander.answers import CommanderAnswer, DispatchAnswer
    from ppma.core.commander.assemble import Settings, assemble
    from ppma.core.commander.call import SpaceView
    from ppma.core.commander.mission_ops import MissionView
    from ppma.core.commander.wakes import WokeBy
    from ppma.core.surface.entry import Unplaced
    from ppma_contracts.manifest import AppManifest, EventTypeDecl
    from tests.core.commander import helpers

    owner = helpers.entry("situation").model_copy(
        update={
            "entry_id": "situation",
            "unplaced": Unplaced(presupposes="a booking") if unplaced else None,
        }
    )
    manifest = AppManifest(
        app="notes",
        version="1.0.0",
        display_name="Notes",
        emits=(
            EventTypeDecl(
                type="notes.page_saved", description="saved", payload_schema={"type": "object"}
            ),
            EventTypeDecl(
                type="notes.page_deleted", description="deleted", payload_schema={"type": "object"}
            ),
        ),
    )
    view = SpaceView(
        space=helpers.SPACE,
        entries={"situation": owner},
        external=(owner,),
        open_work={},
        work={},
        plans={},
        usage={},
        guide="",
        plugin_refs=(),
        manifests={"notes": manifest},
        missions=MissionView(enabled=True),
    )
    answer = CommanderAnswer(
        dispatch=DispatchAnswer(
            goal="watch the note",
            about=["situation"],
            completion_criteria=["review the change"],
            stop_conditions=["the watch expires"],
            watch={
                "owner_entry": "situation",
                "until": (helpers.NOW + timedelta(days=8)).isoformat(),
                "review_at": (helpers.NOW + timedelta(days=2)).isoformat(),
                "matcher": {
                    "clauses": [{"app": "notes", "event_type": "notes.page_saved"}],
                    "except_": [{"app": except_app, "event_type": "notes.page_deleted"}],
                },
            },
        )
    )
    return assemble(
        view,
        WokeBy(kinds=("surface",), refs=("situation",)),
        answer,
        cost=Cost(),
        settings=Settings(
            now=helpers.NOW,
            ids=helpers.ids(),
            default_deadline=timedelta(hours=1),
            mission_seconds=60,
        ),
    )


def test_an_unplaced_owner_never_starts_a_watch() -> None:
    """Rule 12 withholds it first; this check keeps it true if assembly reorders (#170 F11)."""
    proposal = _assemble_watch(unplaced=True)
    assert proposal.dispatch is None
    assert any("situation" in item for item in proposal.unmet)
    assert _assemble_watch(unplaced=False).dispatch is not None


def test_an_exclusion_must_name_a_linked_event_and_never_sources_the_watch() -> None:
    """An unlinked exclusion is as invalid as a clause, and only includes source (#170 F14)."""
    refused = _assemble_watch(unplaced=False, except_app="unlinked")
    assert refused.dispatch is None
    assert any("linked app" in item for item in refused.unmet)
    dispatch = _assemble_watch(unplaced=False).dispatch
    assert dispatch is not None
    assert dispatch.watch is not None
    assert dispatch.watch.matcher.except_
    sourced = {source.type for source in dispatch.flow_sources}
    assert "notes.page_saved" in sourced
    assert "notes.page_deleted" not in sourced


def test_a_generic_continue_claim_needs_the_watch_in_its_words() -> None:
    """``continue`` alone often describes unrelated work, so it needs the watch named (#170 F15)."""
    from types import SimpleNamespace
    from typing import Any, cast

    from ppma.core.commander.assemble import _claims_control
    from ppma.core.commander.mission_ops import MissionCommand
    from ppma.core.records import INBOX_APP
    from ppma_contracts.standard import UI_NOTIFY

    command = MissionCommand(op="continue", task_id="task-1", task_revision=0, owner_epoch=0)
    view = cast(Any, SimpleNamespace(manifests={}, space="me", missions=SimpleNamespace(tasks=())))

    def notice(body: str) -> Any:
        return SimpleNamespace(
            type=UI_NOTIFY,
            target=INBOX_APP,
            args={"title": "About the thesis", "body": body},
            about=(),
            premises=(),
        )

    assert not _claims_control(notice("I will continue monitoring the weather"), command, view)
    assert not _claims_control(notice("continuing with the report"), command, view)
    assert _claims_control(notice("continuing the watch"), command, view)


@pytest.mark.anyio
async def test_unreadable_records_do_not_stop_the_watch_work() -> None:
    """Retained state may be unreadable; one such row must not block the rest (#170 F17)."""
    from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control import keys
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import ingested_sequence
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    watch = _spec()
    task = await harness.task(
        watch=watch, lifecycle=TaskLifecycle.WAITING, execution=ExecutionCondition.STOPPED
    )
    broken_task = MissionWrite(
        "mission_tasks/broken", {"task_id": "broken", "watch": {"until": "?"}}
    )
    broken_input = MissionWrite(
        keys.inputs_prefix(TASK_ID) + "broken", {"task_id": TASK_ID, "ledger_seq": 1}
    )
    live_input = MissionInput(
        task_id=TASK_ID, event_id="event", ledger_seq=2, registered_at=AT, updated_at=AT
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(records=(task, live_input), extra=(broken_task, broken_input)),
        trigger="test.seed",
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    progress_key("event"),
                    {
                        "event_id": "event",
                        "at": AT.isoformat(),
                        "ingestion": {"status": "committed"},
                    },
                ),
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
        ),
        trigger="test.progress",
    )
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )

    await operations.handle(SPACE, MissionOperation(kind="mission.watch_poll", task_id="all"))

    assert await ingested_sequence(harness.state, SPACE, task) == 2
    wakes = await harness.state.list(SPACE, prefix="surface/wake/")
    assert len(wakes) == 1


@pytest.mark.anyio
async def test_an_input_wake_keeps_the_due_review_owed() -> None:
    """An input wake must not consume a review date still in the future (#170 F18)."""
    from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    watch = _spec()
    assert watch.review_at > NOW
    harness = Harness()
    task = await harness.task(
        watch=watch, lifecycle=TaskLifecycle.WAITING, execution=ExecutionCondition.STOPPED
    )
    incoming = MissionInput(
        task_id=TASK_ID, event_id="event", ledger_seq=1, registered_at=AT, updated_at=AT
    )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(task, incoming)), trigger="test.seed"
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    progress_key("event"),
                    {
                        "event_id": "event",
                        "at": AT.isoformat(),
                        "ingestion": {"status": "committed"},
                    },
                ),
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
        ),
        trigger="test.progress",
    )
    instant = NOW
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: instant,
    )
    poll = MissionOperation(kind="mission.watch_poll", task_id="all")

    await operations.handle(SPACE, poll)
    woken = await harness.stored("mission_tasks/" + TASK_ID)
    assert woken["watch_notified_sequence"] == 1
    assert woken["watch_notified_revision"] is None

    instant = watch.review_at
    await operations.handle(SPACE, poll)
    reviewed = await harness.stored("mission_tasks/" + TASK_ID)
    assert reviewed["watch_notified_revision"] == task.task_revision
    assert len(await harness.state.list(SPACE, prefix="surface/wake/")) == 2


@pytest.mark.anyio
async def test_unreadable_routes_and_grants_do_not_stop_expiry_or_extend() -> None:
    """A retained unreadable row must not wedge revocation or extension (#170 F19)."""
    from ppma.common import mission_protocol as wire
    from ppma.core.mission_control import keys
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import reschedule
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import SPACE, TASK_ID, Harness

    harness = Harness()
    watch = _spec()
    task = await harness.task(
        watch=watch, lifecycle=wire.TaskLifecycle.WAITING, execution=wire.ExecutionCondition.STOPPED
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            records=(task,),
            extra=(
                MissionWrite(keys.ROUTES_PREFIX + "broken", {"route_id": "broken"}),
                MissionWrite(keys.SCOPES_PREFIX + "broken", {"scope_id": "broken"}),
            ),
        ),
        trigger="test.seed",
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
        ),
        trigger="test.owner",
    )

    extended = watch.model_copy(
        update={"until": NOW + timedelta(days=12), "review_at": NOW + timedelta(days=9)}
    )
    assert await reschedule(harness.state, SPACE, task, extended, now=NOW) is not None

    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: watch.until,
    )
    await operations.handle(SPACE, MissionOperation(kind="mission.watch_poll", task_id="all"))

    ended = await harness.stored("mission_tasks/" + TASK_ID)
    assert ended["lifecycle"] == "revoked"


@pytest.mark.anyio
async def test_an_input_sort_key_survives_a_malformed_ledger_sequence() -> None:
    """A retained input with a non-integer ledger_seq must not break the sort (#170 F21)."""
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control import keys
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.operations import MissionOperation, MissionOperations
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import ingested_sequence
    from tests.core.commander import helpers
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    task = await harness.task(watch=_spec(), watch_notified_sequence=0)
    incoming = MissionInput(
        task_id=TASK_ID, event_id="event", ledger_seq=2, registered_at=AT, updated_at=AT
    )
    broken = MissionWrite(
        keys.inputs_prefix(TASK_ID) + "broken", {"task_id": TASK_ID, "ledger_seq": "two"}
    )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(task, incoming), extra=(broken,)), trigger="test.seed"
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    progress_key("event"),
                    {
                        "event_id": "event",
                        "at": AT.isoformat(),
                        "ingestion": {"status": "committed"},
                    },
                ),
                MissionWrite(
                    "surface/entries/situation",
                    helpers.entry("situation").model_dump(mode="json"),
                ),
            )
        ),
        trigger="test.progress",
    )

    assert await ingested_sequence(harness.state, SPACE, task) == 2
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
    )
    await operations.handle(SPACE, MissionOperation(kind="mission.watch_poll", task_id="all"))
    assert len(await harness.state.list(SPACE, prefix="surface/wake/")) == 1


@pytest.mark.anyio
async def test_a_coercible_input_keeps_its_place_in_the_ledger_order() -> None:
    """A numeric-string sequence must not sort first and step the watermark (#170 F22)."""
    from ppma.core.ingestor.progress import progress_key
    from ppma.core.mission_control import keys
    from ppma.core.mission_control.models import MissionInput
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite
    from ppma.core.mission_control.watch_plans import ingested_sequence
    from tests.core.facade.test_mission_messages import AT, SPACE, TASK_ID, Harness

    harness = Harness()
    task = await harness.task(watch_notified_sequence=0)
    lower = MissionInput(
        task_id=TASK_ID, event_id="lower", ledger_seq=1, registered_at=AT, updated_at=AT
    )
    higher = MissionWrite(
        keys.inputs_prefix(TASK_ID) + "higher",
        {
            **MissionInput(
                task_id=TASK_ID, event_id="higher", ledger_seq=2, registered_at=AT, updated_at=AT
            ).model_dump(mode="json"),
            "ledger_seq": "2",
        },
    )
    await harness.committer.commit_mission(
        SPACE, MissionCommit(records=(task, lower), extra=(higher,)), trigger="test.seed"
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    progress_key("higher"),
                    {
                        "event_id": "higher",
                        "at": AT.isoformat(),
                        "ingestion": {"status": "committed"},
                    },
                ),
            )
        ),
        trigger="test.progress",
    )

    assert await ingested_sequence(harness.state, SPACE, task) == 0
