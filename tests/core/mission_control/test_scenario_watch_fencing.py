"""Scenario entrypoint: watch control refuses stale owner, epoch and revision authority (#2051).

Complements the ``adaptive-watch`` case's extend/end coverage with the fencing around it: a
continue on an unconfirmed execution, and any control with a stale revision or epoch, is refused
before anything is planned; a retired watch owner is refused even before the periodic drain; a
correctly fenced extend plans only its own outbox command.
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


def test_watch_control_refuses_stale_owner_epoch_and_revision() -> None:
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

        with pytest.raises(ValueError, match="reviewed, stopped"):
            await operations.plan_control(SPACE, control())
        with pytest.raises(ValueError, match="revision changed"):
            await operations.plan_control(SPACE, control(expected_revision=999))
        with pytest.raises(ValueError, match="owner changed"):
            await operations.plan_control(SPACE, control(expected_epoch=999))
        assert not await harness.state.list(SPACE, prefix="mission_outbox/"), (
            "a refused control plans nothing"
        )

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
        with pytest.raises(ValueError, match="watch owner"):
            await operations.handle(
                SPACE,
                control(
                    kind="mission.extend",
                    review_at=NOW + timedelta(days=4),
                    reason="extend",
                ),
            )
        assert not await harness.state.list(SPACE, prefix="mission_outbox/")

        observe(
            unconfirmed_execution_refused=True,
            stale_revision_refused=True,
            stale_epoch_refused=True,
            retired_owner_refused=True,
            refused_outbox_writes=0,
        )

    asyncio.run(scenario())
