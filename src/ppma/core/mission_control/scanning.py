"""Bounded, Core-authorized ledger-to-Missions input registration and replay."""

from collections.abc import Callable
from datetime import datetime

from ppma.common import mission_protocol as wire
from ppma.core import records
from ppma.core.flow.labels import SENSITIVE
from ppma.core.flow.load import load_labeller
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    InputDisposition,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionRecord,
    MissionRoute,
    MissionScan,
    MissionScope,
    MissionTask,
    OutboxKind,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.surface.entry import EventSource
from ppma.storage.ports.read import EventLedgerReader, StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.flow import Sensitivity


def matches(
    matcher: wire.MissionMatcher, message: Message, labels: tuple[Sensitivity, ...]
) -> bool:
    """Evaluate the same finite OR/AND/exclusion grammar used by the scope proof."""
    values = {
        "app": message.source.app,
        "event_type": message.type,
        "group": message.payload.get("group"),
        "work_uri": message.payload.get("work_uri"),
        "resource_id": message.payload.get("resource_id"),
        "resource_version": message.payload.get("resource_version"),
    }

    def clause_matches(clause: wire.MatchClause) -> bool:
        return all(
            value is None or values[name] == value
            for name, value in clause.model_dump(exclude={"labels"}).items()
        ) and set(clause.labels) <= set(labels)

    return any(clause_matches(c) for c in matcher.clauses) and not any(
        clause_matches(c) for c in matcher.except_
    )


class MissionScanner:
    """Build a single atomic input/cursor plan; never advance past unregistered work."""

    def __init__(
        self,
        state: StateReader,
        ledger: EventLedgerReader,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
    ) -> None:
        self.state, self.ledger, self.ids, self.clock = state, ledger, ids, clock
        self._offset: dict[str, int] = {}

    async def plan(self, space: str) -> MissionCommit | None:
        now, head = self.clock(), await self.ledger.head(space)
        labeller = await load_labeller(self.state, space)
        changes: dict[str, MissionRecord] = {}
        pending_by_task: dict[str, list[MissionInput]] = {}
        intents = []
        routes = await self.state.list(space, prefix=keys.ROUTES_PREFIX)
        offset = self._offset.get(space, 0) % max(1, len(routes))
        selected_routes = (list(routes[offset:]) + list(routes[:offset]))[:64]
        self._offset[space] = offset + len(selected_routes)
        for stored in selected_routes:
            route = MissionRoute.model_validate(stored.value)
            if not route.delivering or (route.expires_at is not None and route.expires_at <= now):
                continue
            task_record = await self.state.get(space, keys.task_key(route.task_id))
            grant_record = await self.state.get(space, keys.scope_key(route.scope_id))
            if task_record is None or grant_record is None:
                continue
            task, grant = (
                MissionTask.model_validate(task_record.value),
                MissionScope.model_validate(grant_record.value),
            )
            if (
                not grant.live
                or (grant.expires_at is not None and grant.expires_at <= now)
                or task.owner_epoch != route.owner_epoch
                or grant.owner_epoch != task.owner_epoch
                or grant.task_id != task.task_id
                or task.lifecycle
                in (
                    wire.TaskLifecycle.REVOKED,
                    wire.TaskLifecycle.COMPLETED,
                    wire.TaskLifecycle.FAILED,
                )
            ):
                continue
            dispatch = await self.state.get(
                space, records.dispatch_key(task.source_dispatch_id or "")
            )
            request = records.dispatch_request(dispatch.value) if dispatch else None
            if request is None:
                continue
            allowed = request.sensitivity if request.sensitivity is not None else SENSITIVE
            scan_record = await self.state.get(space, keys.scan_key(route.route_id))
            scan = (
                MissionScan.model_validate(scan_record.value)
                if scan_record
                else MissionScan(
                    route_id=route.route_id,
                    task_id=task.task_id,
                    route_revision=route.route_revision,
                    boundary=route.start_sequence,
                    cursor=(
                        min(route.start_sequence, max(0, route.backfill_start_sequence - 1))
                        if route.backfill_start_sequence is not None
                        else route.start_sequence
                    ),
                    backfill_until=route.backfill_end_sequence,
                    updated_at=now,
                )
            )
            if task.task_id not in pending_by_task:
                pending_by_task[task.task_id] = [
                    MissionInput.model_validate(r.value)
                    for r in await self.state.list(space, prefix=keys.inputs_prefix(task.task_id))
                ]
            pending = pending_by_task[task.task_id]
            count = sum(item.open for item in pending)
            cursor = scan.cursor
            for entry in await self.ledger.read(space, after=cursor, limit=64):
                message = entry.message
                labels = tuple(
                    Sensitivity(label)
                    for label in sorted(
                        labeller.labels(EventSource(app=message.source.app, type=message.type))
                    )
                )
                selected = (
                    message.is_event
                    and message.source.app != "ppma"
                    and (
                        entry.seq > route.start_sequence
                        or (
                            grant.historical
                            and route.backfill_start_sequence is not None
                            and route.backfill_start_sequence <= entry.seq
                            and (
                                route.backfill_end_sequence is None
                                or entry.seq <= route.backfill_end_sequence
                            )
                            and (
                                grant.history_start_sequence is None
                                or entry.seq >= grant.history_start_sequence
                            )
                            and (
                                grant.history_end_sequence is None
                                or entry.seq <= grant.history_end_sequence
                            )
                        )
                    )
                    and (
                        matches(route.matcher, message, labels)
                        and matches(grant.matcher, message, labels)
                    )
                )
                if selected:
                    key = keys.input_record_key(task.task_id, message.id, "event")
                    previous = changes.get(key) or await self.state.get(space, key)
                    if previous is None:
                        blocked = not (set(label.value for label in labels) - {"general"}) <= set(
                            allowed
                        )
                        # A blocked observation consumes no delivery capacity, so the cap must
                        # never stop the cursor on it: record the reference and advance, or the
                        # route pins here and B4's retained-blocked guarantee fails.
                        if not blocked and count >= inputs.PENDING_CAP:
                            break
                        item = MissionInput(
                            task_id=task.task_id,
                            event_id=message.id,
                            ledger_seq=entry.seq,
                            route_refs=(route.route_id,),
                            labels=labels,
                            disposition=(
                                InputDisposition.BLOCKED if blocked else InputDisposition.NONE
                            ),
                            disposition_reason=(
                                "event sensitivity exceeds the dispatch authorization"
                                if blocked
                                else None
                            ),
                            # Keep the ledger reference and reason, never copy unauthorized data
                            # into the task context. A blocked match must not pin the route cursor.
                            content=None
                            if blocked
                            else wire.ContentRef(
                                kind=wire.ContentKind.TEXT,
                                text=message.model_dump_json(),
                                labels=labels,
                                source_event_ids=(message.id,),
                            ),
                            registered_at=now,
                            updated_at=now,
                        )
                        changes[key] = item
                        pending.append(item)
                        count += int(item.open)
                cursor = entry.seq
            # One assignment per binding and logical key, shared by all overlapping routes.
            if (
                task.binding is not None
                and task.execution
                in {
                    wire.ExecutionCondition.STARTING,
                    wire.ExecutionCondition.RUNNING,
                    wire.ExecutionCondition.WAITING,
                }
                and task.lifecycle in (wire.TaskLifecycle.RUNNING, wire.TaskLifecycle.WAITING)
            ):
                eligible = (
                    item
                    for item in sorted(pending, key=lambda x: x.ledger_seq)
                    if item.open and item.content is not None and route.route_id in item.route_refs
                )
                for item in list(eligible)[:64]:
                    if (
                        not item.open
                        or item.content is None
                        or route.route_id not in item.route_refs
                    ):
                        continue
                    input_key = keys.input_key(item.event_id, item.input_kind)
                    binding_key = keys.binding_key(
                        task.owner_epoch, task.binding.dispatch_id, task.binding.attempt_id
                    )
                    assignment_key = keys.input_attempt_key(input_key, binding_key)
                    if await self.state.get(space, assignment_key) or assignment_key in changes:
                        continue
                    message_id = self.ids()
                    assignment = MissionInputAttempt(
                        input_key=input_key,
                        task_id=task.task_id,
                        binding=binding_key,
                        owner_epoch=task.owner_epoch,
                        dispatch_id=task.binding.dispatch_id,
                        attempt_id=task.binding.attempt_id,
                        send_message_id=message_id,
                        created_at=now,
                    )
                    delivery = wire.CoreToMission(
                        message_id=message_id,
                        space=space,
                        task_id=task.task_id,
                        owner_epoch=task.owner_epoch,
                        task_revision=task.task_revision,
                        dispatch_id=task.binding.dispatch_id,
                        attempt_id=task.binding.attempt_id,
                        occurred_at=now,
                        type="event.input",
                        payload=wire.EventInputPayload(
                            delivery_key=assignment_key,
                            routes=(
                                wire.RouteRef(
                                    route_id=route.route_id, route_revision=route.route_revision
                                ),
                            ),
                            event_id=item.event_id,
                            ledger_seq=item.ledger_seq,
                            input_kind=item.input_kind,
                            content=(item.content,),
                        ),
                    )
                    changes[assignment_key] = assignment
                    intents.append(
                        MissionOutbox(
                            message_id=message_id,
                            task_id=task.task_id,
                            kind=OutboxKind.EVENT_INPUT,
                            body=delivery.model_dump(mode="json"),
                            body_hash=wire.body_digest(delivery),
                            owner_epoch=task.owner_epoch,
                            dispatch_id=delivery.dispatch_id,
                            attempt_id=delivery.attempt_id,
                            route_id=route.route_id,
                            input_key=assignment_key,
                            created_at=now,
                            updated_at=now,
                        )
                    )
            if cursor != scan.cursor or scan_record is None or scan.live_joined != (cursor >= head):
                changes[keys.scan_key(route.route_id)] = scan.model_copy(
                    update={
                        "cursor": cursor,
                        "live_joined": cursor >= head,
                        "unregistered": max(0, head - cursor),
                        "updated_at": now,
                    }
                )
            if cursor >= head and route.state is wire.RouteState.INSTALLED:
                changes[keys.route_key(route.route_id)] = route.model_copy(
                    update={"state": wire.RouteState.ACTIVE, "activated_at": now}
                )
        return (
            MissionCommit(records=tuple(changes.values()), intents=tuple(intents))
            if changes
            else None
        )
