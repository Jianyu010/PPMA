"""Durable, bounded watch subscriptions and review wakes, committed only by Core (#170)."""

import logging
from collections.abc import Callable
from datetime import datetime

from pydantic import ValidationError

from ppma.common import mission_protocol as wire
from ppma.core.ingestor.progress import parse, progress_key
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    MissionInput,
    MissionOutbox,
    MissionRoute,
    MissionScope,
    MissionTask,
    OutboxKind,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.core.mission_control.watch import WatchSpec
from ppma.core.surface.entry import Entry
from ppma.storage.ports.read import StateReader, StateRecord

logger = logging.getLogger(__name__)

INPUT_SCAN = 64
"""Most open inputs one watch poll probes, so many watches cannot flood the store (#170 F16)."""


async def require_live_owner(state: StateReader, space: str, task: MissionTask) -> None:
    """Recheck in the authorizing CAS and launch claim, not just on the periodic drain."""
    if task.watch is None:
        return
    found = await state.get(space, "surface/entries/" + task.watch.owner_entry)
    owner = Entry.model_validate(found.value) if found else None
    if owner is None or not owner.active or owner.is_unplaced:
        raise ValueError("watch owner is unavailable, retired or unplaced")


def subscribe(
    task: MissionTask, *, decision_id: str, now: datetime, ids: Callable[[], str]
) -> MissionCommit:
    """The Commander may supply an exact subscription as well as a grant (ADR-0044)."""
    assert task.watch is not None
    watch = task.watch
    scope_id, route_id, message_id = ids(), ids(), ids()
    grant = MissionScope(
        scope_id=scope_id,
        task_id=task.task_id,
        owner_epoch=task.owner_epoch,
        matcher=watch.matcher,
        expires_at=watch.until,
        granted_decision_id=decision_id,
        authorization_refs=(watch.owner_entry,),
        created_at=now,
    )
    task = task.model_copy(
        update={"scope_ids": (scope_id,), "watch_scope_id": scope_id, "watch_route_id": route_id}
    )
    route = MissionRoute(
        route_id=route_id,
        task_id=task.task_id,
        scope_id=scope_id,
        owner_epoch=task.owner_epoch,
        route_revision=0,
        matcher=watch.matcher,
        reason="Core-approved continuing watch",
        about=(watch.owner_entry,),
        state=wire.RouteState.INSTALLED,
        start_sequence=0,
        expires_at=watch.until,
        installed_at=now,
        created_at=now,
    )
    message = wire.CoreToMission(
        message_id=message_id,
        space=task.space,
        task_id=task.task_id,
        owner_epoch=task.owner_epoch,
        task_revision=task.task_revision,
        occurred_at=now,
        type="route.result",
        payload=wire.RouteResultPayload(
            request_message_id=message_id,
            scope_id=scope_id,
            state=wire.RouteState.INSTALLED,
            route_id=route_id,
            route_revision=0,
            start_sequence=0,
        ),
    )
    intent = MissionOutbox(
        message_id=message_id,
        task_id=task.task_id,
        kind=OutboxKind.ROUTE_RESULT,
        body=message.model_dump(mode="json"),
        body_hash=wire.body_digest(message),
        owner_epoch=task.owner_epoch,
        created_at=now,
        updated_at=now,
    )
    return MissionCommit(
        records=(task, grant, route), intents=(intent,), boundary_routes=(route_id,)
    )


async def reschedule(
    state: StateReader, space: str, task: MissionTask, watch: WatchSpec, *, now: datetime
) -> MissionCommit:
    """Only the Core extends time authorization; matcher and owner cannot be widened here."""
    assert task.watch is not None
    if watch.until <= now or not now < watch.review_at <= watch.until:
        raise ValueError("watch needs a future review within its lifetime")
    if task.lifecycle in {
        wire.TaskLifecycle.REVOKED,
        wire.TaskLifecycle.COMPLETED,
        wire.TaskLifecycle.FAILED,
    }:
        raise ValueError("terminal watch cannot be extended")
    changed = [
        task.model_copy(
            update={
                "watch": watch,
                "task_revision": task.task_revision + 1,
                "watch_notified_revision": None,
                "updated_at": now,
            }
        )
    ]
    grants = []
    routes = []
    # Extend only the subscription this watch installed. An owner's separate grant (or a route
    # with its own shorter expiry) keeps the bound the owner approved: extending the watch must
    # never widen or truncate an authorization it did not create (#170 review F2).
    for row in await state.list(space, prefix=keys.SCOPES_PREFIX):
        try:
            grant = MissionScope.model_validate(row.value)
        except ValidationError:
            # An unrelated unreadable grant must not block every watch extension (#170 F19).
            logger.warning("unreadable mission scope %s skipped by watch extend", row.key)
            continue
        if grant.live and grant.scope_id == task.watch_scope_id:
            grants.append(grant.model_copy(update={"expires_at": watch.until}))
    for row in await state.list(space, prefix=keys.ROUTES_PREFIX):
        try:
            route = MissionRoute.model_validate(row.value)
        except ValidationError:
            logger.warning("unreadable mission route %s skipped by watch extend", row.key)
            continue
        if route.delivering and route.route_id == task.watch_route_id:
            routes.append(route.model_copy(update={"expires_at": watch.until}))
    return MissionCommit(records=(*changed, *grants, *routes))


def review_wake(
    task: MissionTask,
    *,
    now: datetime,
    wake_id: str,
    sequence: int = 0,
    due: bool = False,
) -> MissionCommit:
    """A due date means ask the Commander, never invent an all-clear from silence.

    Only a wake that covers the due review consumes it: an input-driven wake leaves
    ``watch_notified_revision`` alone so the review date still asks for a decision (#170 F18).
    """
    assert task.watch is not None
    note = WakeNote(
        kinds=("mission_watch",), refs=(task.task_id, task.watch.owner_entry), at=now
    ).model_dump(mode="json")
    note["text"] = (
        "Review the continuing watch using current evidence. Decide whether to extend, "
        "continue analysis, or finish early. Silence alone is not evidence of success."
    )
    return MissionCommit(
        records=(
            task.model_copy(
                update={
                    "watch_notified_revision": (
                        task.task_revision if due else task.watch_notified_revision
                    ),
                    "watch_notified_sequence": sequence,
                }
            ),
        ),
        extra=(MissionWrite("surface/wake/" + wake_id, note),),
    )


def _ledger_order(row: StateRecord) -> tuple[int, int]:
    """Sort by the readable ledger sequence, unreadable rows last (#170 F21, F22).

    A numeric string or whole float is coercible by ``MissionInput``, so it must keep its real
    place in the order; sorting it first would let it advance the watermark over a lower input
    whose ingestion has not committed yet.
    """
    value = row.value.get("ledger_seq")
    if isinstance(value, int) and not isinstance(value, bool):
        return (0, value)
    if isinstance(value, (str, float)):
        try:
            return (0, int(value))
        except (TypeError, ValueError, OverflowError):
            return (1, 0)
    return (1, 0)


async def ingested_sequence(state: StateReader, space: str, task: MissionTask) -> int:
    """Fast routing cannot wake reasoning about new facts before ingestion commits.

    Advance only over the contiguous prefix of open inputs: taking the maximum committed ledger
    sequence would step over a lower input whose ingestion commits later, and that event would
    then never wake the watch (#170 review F4).
    """
    sequence = task.watch_notified_sequence
    probed = 0
    rows = sorted(
        await state.list(space, prefix=keys.inputs_prefix(task.task_id)),
        key=_ledger_order,
    )
    for row in rows:
        try:
            item = MissionInput.model_validate(row.value)
        except ValidationError:
            logger.warning("unreadable mission input %s skipped by watch poll", row.key)
            continue
        if not item.open or item.ledger_seq <= sequence:
            continue
        if probed >= INPUT_SCAN:
            break
        probed += 1
        record = await state.get(space, progress_key(item.event_id))
        progress = parse(dict(record.value)) if record else None
        if progress and progress.ingestion and progress.ingestion.status == "committed":
            sequence = item.ledger_seq
        else:
            break
    return sequence
