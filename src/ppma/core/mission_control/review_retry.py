"""Durable, Core-committed pacing for failed staged-result reviews (PR #1477 F22)."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from ppma.common.mission_protocol import TaskLifecycle
from ppma.core.mission_control.inputs import retry_delay
from ppma.core.mission_control.models import MissionTask
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.storage.ports.read import StateReader

REVIEW_FAILURE_LIMIT = 3
REVIEW_BLOCKED_REASON = "mission report review blocked after 3 failures"


def review_due(value: Mapping[str, Any], now: datetime) -> bool:
    """No model work before the due instant, after completion, or after the durable cap."""
    if (
        value.get("reviewed")
        or value.get("review_retry_blocked")
        or int(value.get("review_retry_count", 0)) >= REVIEW_FAILURE_LIMIT
    ):
        return False
    due = value.get("review_retry_at")
    return due is None or datetime.fromisoformat(str(due)) <= now


async def record_review_failure(
    state: StateReader, space: str, task: MissionTask, attempt_id: str, *, now: datetime
) -> MissionCommit | None:
    """Retain the owed result and receipt; only Core commits retry diagnostics and blocking."""
    key = "staged_mission_results/" + attempt_id
    staged = await state.get(space, key)
    if staged is None or staged.value.get("reviewed") or staged.value.get("review_retry_blocked"):
        return None
    if staged.value.get("task_id") != task.task_id:
        raise ValueError("review retry belongs to another task")
    failures = int(staged.value.get("review_retry_count", 0)) + 1
    blocked = failures >= REVIEW_FAILURE_LIMIT
    extra = MissionWrite(
        key,
        {
            **staged.value,
            "review_retry_count": failures,
            "review_retry_at": None
            if blocked
            else (now + timedelta(seconds=retry_delay(failures))).isoformat(),
            "review_retry_blocked": blocked,
        },
    )
    records: tuple[MissionTask, ...] = ()
    if (
        blocked
        and task.binding is not None
        and task.binding.attempt_id == attempt_id
        and task.lifecycle
        not in {TaskLifecycle.COMPLETED, TaskLifecycle.FAILED, TaskLifecycle.REVOKED}
    ):
        records = (
            task.model_copy(update={"blocked_reason": REVIEW_BLOCKED_REASON, "updated_at": now}),
        )
    return MissionCommit(records=records, extra=(extra,))
