"""Acceptance tests for transport reconciliation (handoff 2026-10-22 §15).

A control's send intent is cleared by its answer, never by its delivery receipt. An ``unknown``
answer leaves the intent retryable until the inspections it budgets are spent, and only then is
the intent blocked (#1939).
"""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.common.mission_protocol import ControlOperation
from ppma.core.commit import Committer
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionControl,
    MissionOutbox,
    OutboxKind,
    OutboxState,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.transport import transport_plan
from ppma.storage.adapters.memory import InMemoryStateStore, in_memory_storage

SPACE = "me"
TASK_ID = "01JG6MISSIONTASK00000000000"
CONTROL_ID = "01JG6MISSIONCONTROL00000000"
MESSAGE_ID = "01JG6MISSIONMESSAGE00000000"
NOW = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)


def _control(*, inspects: int) -> MissionControl:
    return MissionControl(
        control_id=CONTROL_ID,
        message_id=MESSAGE_ID,
        task_id=TASK_ID,
        operation=ControlOperation.REVOKE,
        request_revision=1,
        current_epoch=1,
        target_epoch=0,
        target_attempts=("01JG6MISSIONATTEMPT0000000",),
        commit_ref="mission.control:1",
        state=ControlState.UNKNOWN,
        inspects=inspects,
        blocked_reason=f"control {CONTROL_ID} ended unknown",
        created_at=NOW,
        updated_at=NOW,
    )


def _intent() -> MissionOutbox:
    return MissionOutbox(
        message_id=MESSAGE_ID,
        task_id=TASK_ID,
        kind=OutboxKind.CONTROL,
        body={"type": "task.control"},
        body_hash="0" * 64,
        owner_epoch=0,
        control_id=CONTROL_ID,
        state=OutboxState.ACKED,
        attempts=1,
        sent_at=NOW,
        acked_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )


async def _seed(inspects: int) -> tuple[InMemoryStateStore, Committer]:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    await committer.commit_mission(
        SPACE,
        MissionCommit(records=(_control(inspects=inspects), _intent())),
        trigger="test.seed",
    )
    return state, committer


async def _settled_intent(inspects: int) -> dict[str, object]:
    """The send intent as the plan leaves it, committed so the record the store holds is read."""
    state, committer = await _seed(inspects=inspects)
    plan = await transport_plan(state, SPACE, NOW + timedelta(seconds=31))
    assert plan is not None
    await committer.commit_mission(SPACE, plan, trigger="test.transport")
    stored = await state.get(SPACE, keys.outbox_key(MESSAGE_ID))
    assert stored is not None
    return dict(stored.value)


@pytest.mark.anyio
async def test_an_unknown_control_with_inspections_left_is_retried() -> None:
    intent = await _settled_intent(inspects=1)
    assert intent["state"] == OutboxState.PENDING.value
    assert intent["next_due_at"] is not None


@pytest.mark.anyio
async def test_an_unknown_control_with_inspections_spent_blocks_its_send_intent() -> None:
    # The budget ``_on_control`` counts is the one this plan spends: once it is gone the send
    # intent reaches a terminal state instead of being re-delivered for as long as the server runs.
    intent = await _settled_intent(inspects=inputs.MAX_INSPECTS)
    assert intent["state"] == OutboxState.BLOCKED.value
