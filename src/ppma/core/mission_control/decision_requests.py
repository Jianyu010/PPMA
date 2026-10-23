"""Recheck durable decision dependencies and publish one correlated Commander wake."""

from collections.abc import Callable
from datetime import datetime

from ppma.core.commander.wakes import wake_key
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.mission_control import dependencies, keys
from ppma.core.mission_control.evidence import MissionEvidence
from ppma.core.mission_control.models import (
    DecisionStatus,
    MissionDecisionRequest,
    MissionDependency,
    MissionTask,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.storage.ports.read import StateReader


async def refresh_decisions(
    state: StateReader,
    evidence: MissionEvidence,
    space: str,
    *,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
) -> MissionCommit | None:
    """A retry does not invent readiness, and an old owner's question never gains authority."""
    changed = []
    extra = []
    now = clock()
    for record in await state.list(space, prefix=keys.DECISION_REQUESTS_PREFIX):
        request = MissionDecisionRequest.model_validate(record.value)
        if request.status in (DecisionStatus.RESOLVED, DecisionStatus.BLOCKED):
            continue
        found = await state.get(space, keys.task_key(request.task_id))
        task = MissionTask.model_validate(found.value) if found else None
        if task is None or (request.owner_epoch, request.task_revision) != (
            task.owner_epoch,
            task.task_revision,
        ):
            changed.append(
                request.model_copy(
                    update={
                        "status": DecisionStatus.BLOCKED,
                        "blocked_reason": "task authority changed",
                        "updated_at": now,
                    }
                )
            )
            if request.wake_ref:
                extra.append(MissionWrite(request.wake_ref, None))
            continue
        if request.wake_ref:
            continue
        resolved = []
        for raw in request.requires_commits:
            dependency = dependencies.parse_commit_ref(raw)
            value = await evidence.evidence(space, dependency)
            resolved.append(
                MissionDependency(
                    ref=raw, state=dependencies.dependency_state(value, kind=dependency.kind)
                )
            )
        progress = dependencies.progress(resolved)
        ref = wake_key(ids()) if progress.ready else None
        updated = request.model_copy(
            update={"dependencies": tuple(resolved), "status": progress.status(), "wake_ref": ref}
        )
        if updated != request:
            changed.append(updated)
        if ref:
            extra.append(
                MissionWrite(
                    ref,
                    WakeNote(
                        kinds=("mission_decision",), refs=(request.request_id,), at=now
                    ).model_dump(mode="json")
                    | {"text": request.question, "mission_request_id": request.request_id},
                )
            )
    return MissionCommit(records=tuple(changed), extra=tuple(extra)) if changed else None
