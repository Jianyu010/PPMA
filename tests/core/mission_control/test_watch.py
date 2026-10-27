"""Core-owned adaptive watch bounds, independent of any domain or fixed duration (#170)."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ppma.core.mission_control.watch import WatchSpec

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
