"""Scenario entrypoint: watch control refuses stale owner, epoch and revision authority (#2051).

Complements the ``adaptive-watch`` case's extend/end coverage with the fencing around it: a
continue on an unconfirmed execution, and any control with a stale revision or epoch, is refused
before anything is planned; a retired watch owner is refused even before the periodic drain; and
one correctly fenced extend reschedules the watch's own task record.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from ppma.core.mission_control.watch import WatchSpec
from tests.core.facade.test_mission_messages import DISPATCH_ID, SPACE, TASK_ID, Harness
from tests.scenarios.missions_observation import observe

NOW = datetime(2026, 10, 27, tzinfo=UTC)


def _watch() -> WatchSpec:
    return WatchSpec.model_validate(
        {
            "owner_entry": "situation",
            "until": NOW + timedelta(days=8),
            "review_at": NOW + timedelta(days=2),
            "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
        }
    )


def test_watch_control_refuses_stale_authority_and_accepts_one_fenced_extend() -> None:
    async def scenario() -> None:
        from ppma.common.mission_protocol import (
            ExecutionCondition,
            TaskLifecycle,
        )
        from ppma.core import records
        from ppma.core.decisions import DispatchRequest
        from ppma.core.mission_control.operations import MissionOperation, MissionOperations
        from ppma.core.mission_control.plan import MissionCommit, MissionWrite
        from ppma.core.surface.entry import Lifecycle
        from ppma.hyper_agent.ports.harness import Budget
        from tests.core.commander import helpers as commander_helpers

        harness = Harness()
        watch = _watch()
        task = await harness.task(watch=watch)  # RUNNING / RUNNING: execution unconfirmed
        await harness.seed(task)
        operations = MissionOperations(
            harness.committer,
            harness.state,
            harness.ledger,
            ids=lambda: next(harness.ids),
            clock=lambda: NOW,
        )

        def control(**overrides: object) -> MissionOperation:
            fields: dict[str, object] = {
                "kind": "mission.continue",
                "task_id": TASK_ID,
                "expected_revision": 0,
                "expected_epoch": 0,
                "review_at": watch.review_at,
                "reason": "new evidence",
            }
            fields.update(overrides)
            return MissionOperation(**fields)

        refusals = {"unconfirmed": False, "revision": False, "epoch": False, "owner": False}

        # A running, unconfirmed execution cannot be continued...
        with pytest.raises(ValueError, match="reviewed, stopped") as caught:
            await operations.plan_control(SPACE, control())
        refusals["unconfirmed"] = "reviewed, stopped" in str(caught.value)
        # ...nor can a control carrying a stale revision or epoch be planned.
        with pytest.raises(ValueError, match="revision changed") as caught:
            await operations.plan_control(SPACE, control(expected_revision=999))
        refusals["revision"] = "revision changed" in str(caught.value)
        with pytest.raises(ValueError, match="owner changed") as caught:
            await operations.plan_control(SPACE, control(expected_epoch=999))
        refusals["epoch"] = "owner changed" in str(caught.value)
        outbox_after_refusals = await harness.state.list(SPACE, prefix="mission_outbox/")
        assert not outbox_after_refusals, "a refused control plans nothing"

        # The same task, stopped and reviewed, still refuses: its owner entry is retired, and
        # retirement wins even before the Host's next mechanical drain runs.
        owner = commander_helpers.entry("situation").model_copy(
            update={"lifecycle": Lifecycle(state="retired")}
        )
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
                        records.dispatch_key(DISPATCH_ID),
                        records.dispatch_request_fields(request),
                    ),
                )
            ),
            trigger="test.seed",
        )
        stopped = await harness.task(
            watch=watch,
            source_dispatch_id=DISPATCH_ID,
            lifecycle=TaskLifecycle.WAITING,
            execution=ExecutionCondition.STOPPED,
        )
        await harness.committer.commit_mission(
            SPACE,
            MissionCommit(records=(stopped,)),
            trigger="test.seed",
        )
        with pytest.raises(ValueError, match="watch owner") as caught:
            await operations.handle(
                SPACE,
                control(
                    kind="mission.extend",
                    review_at=NOW + timedelta(days=4),
                    reason="extend",
                ),
            )
        refusals["owner"] = "watch owner" in str(caught.value)
        outbox_after_owner_refusal = await harness.state.list(SPACE, prefix="mission_outbox/")
        assert not outbox_after_owner_refusal, "the retired-owner refusal planned nothing"

        # A fresh task with an active owner accepts exactly one fenced extend.
        accepted = Harness()
        accepted_task = await accepted.task(
            watch=watch,
            source_dispatch_id=DISPATCH_ID,
            lifecycle=TaskLifecycle.WAITING,
            execution=ExecutionCondition.STOPPED,
        )
        await accepted.seed(accepted_task)
        active_owner = commander_helpers.entry("situation")
        await accepted.committer.commit_mission(
            SPACE,
            MissionCommit(
                extra=(
                    MissionWrite("surface/entries/situation", active_owner.model_dump(mode="json")),
                    MissionWrite(
                        records.dispatch_key(DISPATCH_ID),
                        records.dispatch_request_fields(request),
                    ),
                )
            ),
            trigger="test.seed",
        )
        accepted_operations = MissionOperations(
            accepted.committer,
            accepted.state,
            accepted.ledger,
            ids=lambda: next(accepted.ids),
            clock=lambda: NOW,
        )
        await accepted_operations.handle(
            SPACE,
            control(
                kind="mission.extend",
                task_id=TASK_ID,
                review_at=NOW + timedelta(days=4),
                reason="extend",
            ),
        )
        accepted_rows = await accepted.state.list(SPACE, prefix="mission_tasks/")
        assert len(accepted_rows) == 1, "the fenced extend touched only its own task record"
        extended = await accepted.stored("mission_tasks/" + TASK_ID)
        extend_review_at = extended["watch"]["review_at"]
        requested = (NOW + timedelta(days=4)).isoformat().replace("+00:00", "Z")

        observe(
            unconfirmed_execution_refused=refusals["unconfirmed"],
            stale_revision_refused=refusals["revision"],
            stale_epoch_refused=refusals["epoch"],
            retired_owner_refused=refusals["owner"],
            refused_outbox_writes=len(outbox_after_owner_refusal),
            fenced_extend_committed=extend_review_at == requested,
            fenced_extend_review_at=extend_review_at,
        )

    asyncio.run(scenario())
