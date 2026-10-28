"""Core declares live input only when the deployment's harness takes it (#279, ADR-0044 §6.2).

``inject`` is a declaration, never an inference: a deployment whose harness cannot take a live
input must not tell Missions that it can, or an event would be lost instead of deferred.
"""

from datetime import UTC, datetime

import pytest

from ppma.core import records
from ppma.core.decisions import DispatchRequest
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.hyper_agent.ports.harness import Budget
from ppma_contracts.ids import new_ulid
from tests.core.facade.test_mission_messages import SPACE, Harness

NOW = datetime(2026, 10, 28, tzinfo=UTC)


def _queued(dispatch_id: str) -> MissionWrite:
    """A Core-approved queued dispatch the prepare lane may commission."""
    request = DispatchRequest(
        title="live",
        goal="take the new evidence",
        completion_criteria=("the evidence is accounted for",),
        context=(),
        stop_conditions=("the evidence is stale",),
        budget=Budget(max_wall_seconds=60),
    )
    return MissionWrite(
        records.dispatch_key(dispatch_id),
        {
            "title": "live",
            "status": "queued",
            "decision_id": "decision-1",
            "requested_by": "owner",
            "correlation_id": "correlation",
            "progress": None,
            "summary": "",
            "created_at": NOW.isoformat(),
            **records.dispatch_request_fields(request),
            "attempt": 0,
        },
    )


async def _prepared(*, live_input: bool) -> dict[str, object]:
    harness = Harness()
    dispatch_id = new_ulid()
    await harness.committer.commit_mission(
        SPACE, MissionCommit(extra=(_queued(dispatch_id),)), trigger="test.seed"
    )
    operations = MissionOperations(
        harness.committer,
        harness.state,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=lambda: NOW,
        live_input=live_input,
    )
    await operations.handle(
        SPACE,
        MissionOperation(kind="mission.prepare", task_id=dispatch_id, dispatch_id=dispatch_id),
    )
    task = await harness.stored("mission_tasks/" + dispatch_id)
    capabilities = task["capabilities"]
    assert isinstance(capabilities, dict)
    return capabilities


@pytest.mark.anyio
async def test_prepare_declares_inject_only_when_the_deployment_takes_live_input() -> None:
    assert (await _prepared(live_input=False))["inject"] is False
    declared = await _prepared(live_input=True)
    assert declared["inject"] is True
    assert declared["inspect"] is True, "declaring inject never trades away the other controls"
    assert declared["stop"] is True
