"""Produce committed mission controls from approved dispatches and owner operations."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from ppma.common import mission_protocol as wire
from ppma.core import records
from ppma.core.commit import Applied, Committer
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind, Delta, StaleDecision
from ppma.core.mission_control import keys, lifecycle
from ppma.core.mission_control.assignment import assign_context
from ppma.core.mission_control.backlog import return_backlog
from ppma.core.mission_control.decision_requests import refresh_decisions
from ppma.core.mission_control.evidence import MissionEvidence
from ppma.core.mission_control.models import (
    ControlState,
    MissionAttempt,
    MissionControl,
    MissionOutbox,
    MissionResourceLock,
    MissionScope,
    MissionTask,
    OutboxKind,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.core.mission_control.scanning import MissionScanner
from ppma.core.mission_control.transport import transport_plan
from ppma.hyper_agent.ports.harness import DispatchResult
from ppma.storage.ports.read import EventLedgerReader, StateReader, StateRecord
from ppma_contracts.dispatches import DispatchStatus

logger = logging.getLogger(__name__)

RESULT_ADAPTER = TypeAdapter(DispatchResult)
STAGED_PREFIX = "staged_mission_results/"
COMMIT_ATTEMPTS = 8
"""Use the Core's bounded CAS retry budget (facade/commits.ATTEMPTS), without model retries."""
WATCH_POLL_ACTIONS = 64
"""Most watches one poll settles in one commit; the rest wait for the next poll."""
TERMINAL_LIFECYCLES = frozenset(
    {wire.TaskLifecycle.REVOKED, wire.TaskLifecycle.COMPLETED, wire.TaskLifecycle.FAILED}
)
STALE_TASK_MESSAGES = ("task revision changed", "task owner changed")
"""What a stale poll read reports; a concurrent control already decided the task."""


def merge_watch_plans(plans: Sequence[MissionCommit]) -> MissionCommit | None:
    """One commit settles every watch this poll found, so none waits a poll interval (#170 F8)."""
    if not plans:
        return None
    if len(plans) == 1:
        return plans[0]
    receipts = [plan.receipt for plan in plans if plan.receipt is not None]
    if len(receipts) > 1:
        raise ValueError("a watch poll plan carries at most one receipt")
    return MissionCommit(
        records=tuple(record for plan in plans for record in plan.records),
        intents=tuple(intent for plan in plans for intent in plan.intents),
        receipt=receipts[0] if receipts else None,
        extra=tuple(write for plan in plans for write in plan.extra),
        deletes=tuple(key for plan in plans for key in plan.deletes),
        boundary_routes=tuple(route for plan in plans for route in plan.boundary_routes),
    )


def refuse_dispatch(dispatch: StateRecord, *, reason: str) -> MissionCommit:
    """Close a dispatch the Core will never launch, so the Host stops re-preparing it (#170 F10).

    A refusal is permanent (an expired or retired watch owner, or a duplicate owner): retrying
    the same prepare can only fail the same way, and failing it must not abort the Host's poll.
    """
    return MissionCommit(
        extra=(
            MissionWrite(
                dispatch.key,
                {
                    **dispatch.value,
                    "status": DispatchStatus.FAILED.value,
                    "mission_waiting": False,
                    "summary": reason,
                },
            ),
        )
    )


class MissionBlocked(ValueError):
    """A queued authorization must wait for another execution's confirmed release."""


class MissionOperation(BaseModel):
    """Internal owner/Host operation; never an app command or a model's state delta."""

    model_config = ConfigDict(extra="forbid")
    kind: str
    task_id: str = Field(min_length=1)
    dispatch_id: str | None = None
    attempt_id: str | None = None
    control_id: str | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    expected_epoch: int | None = Field(default=None, ge=0)
    matcher: wire.MissionMatcher | None = None
    expires_at: datetime | None = None
    result: dict[str, Any] | None = None
    artifacts: tuple[dict[str, Any], ...] = ()
    message_id: str | None = None
    spec: wire.TaskSpecUpdate | None = None
    until: datetime | None = None
    review_at: datetime | None = None
    reason: str = ""


def control_intent(control: MissionControl, task: MissionTask, now: datetime) -> MissionOutbox:
    """One immutable publication intent in the same commit as the control."""
    message = wire.CoreToMission(
        message_id=control.message_id,
        space=task.space,
        task_id=task.task_id,
        owner_epoch=control.target_epoch,
        task_revision=task.task_revision,
        dispatch_id=control.dispatch_id,
        attempt_id=control.attempt_id,
        occurred_at=now,
        type="task.control",
        payload=wire.TaskControlPayload(
            operation=control.operation,
            control_id=control.control_id,
            commit_ref=control.commit_ref,
            spec=control.spec,
        ),
    )
    return MissionOutbox(
        message_id=message.message_id,
        task_id=task.task_id,
        kind=OutboxKind.CONTROL,
        body=message.model_dump(mode="json"),
        body_hash=wire.body_digest(message),
        owner_epoch=message.owner_epoch,
        dispatch_id=message.dispatch_id,
        attempt_id=message.attempt_id,
        control_id=control.control_id,
        created_at=now,
        updated_at=now,
    )


class MissionOperations:
    """Core-only producer; every mutation uses the existing commit seam with CAS."""

    def __init__(
        self,
        committer: Committer,
        state: StateReader,
        ledger: EventLedgerReader,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
        live_input: bool = False,
    ) -> None:
        self.committer, self.state = committer, state
        self.ids, self.clock = ids, clock
        # Declared by the deployment, never inferred per attempt (ADR-0044 §6.2): a harness
        # that cannot take live input leaves every event pending for the next turn.
        self._live_input = live_input
        self.scanner = MissionScanner(state, ledger, ids=ids, clock=clock)
        self.evidence = MissionEvidence(state, ledger)
        self._locks: dict[str, asyncio.Lock] = {}

    async def _live_watch(self, space: str, owner_entry: str) -> bool:
        """Whether any non-terminal task still watches it; unreadable rows are skipped."""
        for row in await self.state.list(space, prefix=keys.TASKS_PREFIX):
            try:
                existing = MissionTask.model_validate(row.value)
            except ValidationError:
                logger.warning("unreadable mission task %s skipped for watch ownership", row.key)
                continue
            if (
                existing.watch is not None
                and existing.watch.owner_entry == owner_entry
                and existing.lifecycle not in TERMINAL_LIFECYCLES
            ):
                return True
        return False

    async def handle(self, space: str, operation: MissionOperation) -> Handled:
        """Authorize afresh after a competing commit; no Host storage write path."""
        async with self._locks.setdefault(space, asyncio.Lock()):
            for retry in range(COMMIT_ATTEMPTS):
                version = await self.state.version(space)
                plan = await self._plan(space, operation)
                if plan is not None:
                    try:
                        committed = await self.committer.commit_mission(
                            space,
                            plan,
                            trigger=operation.kind,
                            basis=(operation.task_id,),
                            expected_version=version,
                        )
                    except StaleDecision:
                        if retry == COMMIT_ATTEMPTS - 1:
                            raise
                        await asyncio.sleep(0)  # Let a competing result review finish its commit.
                        continue
                    version = committed.version
                return Handled(
                    ActivationDecision(
                        decision_id=self.ids() if plan is not None else "mission:no-op",
                        kind=DecisionKind.UPDATE_STATE
                        if plan and plan.extra
                        else DecisionKind.NOOP,
                        rationale=operation.kind,
                        deltas=tuple(Delta(w.key, w.value) for w in plan.extra) if plan else (),
                    ),
                    Applied(version, (), ()),
                    mission_work=bool(plan and plan.intents),
                )
        raise AssertionError("unreachable")

    async def plan_control(self, space: str, operation: MissionOperation) -> MissionCommit | None:
        """Plan a Commander lifecycle control; its caller commits with the decision's CAS."""
        if operation.kind not in {
            "mission.pause",
            "mission.resume",
            "mission.revoke",
            "mission.extend",
            "mission.continue",
            "mission.finish",
        }:
            raise ValueError("unsupported Commander Mission control")
        if operation.expected_revision is None or operation.expected_epoch is None:
            raise ValueError("Mission control requires committed revision and epoch")
        return await self._plan(space, operation)

    async def _plan(self, space: str, op: MissionOperation) -> MissionCommit | None:
        now = self.clock()
        if op.kind == "mission.watch_poll":
            from ppma.core.mission_control.watch_plans import ingested_sequence, review_wake
            from ppma.core.surface.entry import Entry

            plans: list[MissionCommit] = []
            for row in await self.state.list(space, prefix=keys.TASKS_PREFIX):
                if len(plans) >= WATCH_POLL_ACTIONS:
                    break
                try:
                    watched = MissionTask.model_validate(row.value)
                except ValidationError:
                    # Mission state deliberately retains unreadable records; one of them must not
                    # stop every other watch from being settled (#170 review F17).
                    logger.warning("unreadable mission task %s skipped by watch poll", row.key)
                    continue
                if watched.watch is None or watched.lifecycle in TERMINAL_LIFECYCLES:
                    continue
                owner = await self.state.get(space, "surface/entries/" + watched.watch.owner_entry)
                try:
                    entry = Entry.model_validate(owner.value) if owner else None
                except ValidationError:
                    logger.warning(
                        "unreadable watch owner %s; treating the watch as unowned",
                        watched.watch.owner_entry,
                    )
                    entry = None
                owner_active = entry is not None and entry.active and not entry.is_unplaced
                if watched.watch.until <= now or not owner_active:
                    try:
                        revoked = await self._plan(
                            space,
                            MissionOperation(
                                kind="mission.revoke",
                                task_id=watched.task_id,
                                expected_revision=watched.task_revision,
                                expected_epoch=watched.owner_epoch,
                                reason="watch lifetime expired or its owning entry retired",
                            ),
                        )
                    except ValueError as exc:
                        # A Commander control won the race between this list and the revoke's
                        # own read. The next poll reads the newer task; failing the drain would
                        # only delay the other watches in it (#170 review F5).
                        if not any(text in str(exc) for text in STALE_TASK_MESSAGES):
                            raise
                        continue
                    if revoked is not None:
                        plans.append(revoked)
                    continue
                sequence = await ingested_sequence(self.state, space, watched)
                due = (
                    watched.watch.review_at <= now
                    and watched.watch_notified_revision != watched.task_revision
                )
                if due or sequence > watched.watch_notified_sequence:
                    plans.append(
                        review_wake(
                            watched,
                            now=now,
                            wake_id=self.ids(),
                            sequence=sequence,
                            due=due,
                        )
                    )
            return merge_watch_plans(plans)
        if op.kind == "mission.transport":
            return await transport_plan(self.state, space, now)
        if op.kind == "mission.scan":
            return await self.scanner.plan(space)
        if op.kind == "mission.decisions":
            return await refresh_decisions(
                self.state, self.evidence, space, clock=self.clock, ids=self.ids
            )
        stored = await self.state.get(space, keys.task_key(op.task_id))
        task = MissionTask.model_validate(stored.value) if stored else None
        if op.kind == "mission.prepare":
            if task is not None:
                return None
            dispatch = await self.state.get(space, records.dispatch_key(op.dispatch_id or ""))
            if dispatch is None or dispatch.value.get("status") != DispatchStatus.QUEUED.value:
                raise ValueError("mission requires a Core-approved queued dispatch")
            request = records.dispatch_request(dispatch.value)
            if request is None or op.dispatch_id != op.task_id:
                raise ValueError("approved dispatch identity/envelope is missing")
            if request.watch is not None:
                # The Commander's duplicate-owner check reads a bounded view, so the authorizing
                # CAS checks every task before it commits a second live watch (#170 review F13).
                if await self._live_watch(space, request.watch.owner_entry):
                    return refuse_dispatch(
                        dispatch,
                        reason="this entry already owns a live watch; control that task",
                    )
                if request.watch.until <= now:
                    return refuse_dispatch(dispatch, reason="watch lifetime expired before launch")
            task = MissionTask(
                task_id=op.task_id,
                space=space,
                work_key=request.work or op.task_id,
                worker_key=request.work or op.task_id,
                partition=request.work or op.task_id,
                task_revision=1,
                owner_epoch=1,
                lifecycle=wire.TaskLifecycle.READY,
                execution=wire.ExecutionCondition.STOPPED,
                capabilities=wire.ExecutionCapabilities(
                    inspect=True, stop=True, inject=self._live_input
                ),
                managed=True,
                source_dispatch_id=op.dispatch_id,
                deadline_at=request.deadline,
                watch=request.watch,
                budget_usd=request.budget.max_cost_usd,
                created_at=now,
                updated_at=now,
            )
            try:
                subscription = None
                if task.watch is not None:
                    from ppma.core.mission_control.watch_plans import subscribe

                    subscription = subscribe(
                        task,
                        decision_id=str(dispatch.value["decision_id"]),
                        now=now,
                        ids=self.ids,
                    )
                    subscribed_task = subscription.records[0]
                    assert isinstance(subscribed_task, MissionTask)
                    task = subscribed_task.model_copy(update={"scope_ids": ()})
                try:
                    prepared = await self._start(
                        space,
                        task,
                        wire.ControlOperation.START,
                        op.dispatch_id,
                        (
                            MissionWrite(
                                dispatch.key,
                                {
                                    **dispatch.value,
                                    "mission_task_id": task.task_id,
                                    # The start settles whatever made the last prepare wait (#1994).
                                    "mission_waiting": False,
                                    "summary": None,
                                },
                            ),
                        ),
                    )
                except MissionBlocked:
                    raise
                except ValueError as exc:
                    if subscription is None:
                        raise
                    # The owner retired (or another launch invariant refused) after the watch was
                    # accepted: permanent, so close the dispatch instead of failing every poll
                    # (#170 review F10).
                    return refuse_dispatch(dispatch, reason=str(exc))
                if subscription is not None:
                    subscribed = subscription.records[0]
                    assert isinstance(subscribed, MissionTask)
                    prepared = MissionCommit(
                        records=(
                            prepared.records[0].model_copy(
                                update={"scope_ids": subscribed.scope_ids}
                            ),
                            *prepared.records[1:],
                            *subscription.records[1:],
                        ),
                        intents=(*prepared.intents, *subscription.intents),
                        extra=prepared.extra,
                        deletes=(*prepared.deletes, *subscription.deletes),
                        boundary_routes=subscription.boundary_routes,
                    )
                return prepared
            except MissionBlocked as exc:
                if dispatch.value.get("mission_waiting") and dispatch.value.get("summary") == str(
                    exc
                ):
                    return None
                return MissionCommit(
                    extra=(
                        MissionWrite(
                            dispatch.key,
                            {**dispatch.value, "mission_waiting": True, "summary": str(exc)},
                        ),
                    )
                )
        if task is None:
            raise ValueError("mission task does not exist")
        if op.expected_revision is not None and op.expected_revision != task.task_revision:
            raise ValueError("task revision changed")
        if op.expected_epoch is not None and op.expected_epoch != task.owner_epoch:
            raise ValueError("task owner changed")
        if op.kind == "mission.claim":
            from ppma.core.mission_control.watch_plans import require_live_owner

            await require_live_owner(self.state, space, task)
            if (
                task.lifecycle is not wire.TaskLifecycle.RUNNING
                or task.binding is None
                or (task.binding.dispatch_id, task.binding.attempt_id)
                != (op.dispatch_id, op.attempt_id)
            ):
                raise ValueError("launch no longer owns the task")
            found = await self.state.get(space, keys.attempt_key(op.attempt_id or ""))
            if found is None:
                raise ValueError("attempt is missing")
            attempt = MissionAttempt.model_validate(found.value)
            if attempt.launch_claimed or attempt.condition is not wire.ExecutionCondition.STARTING:
                raise ValueError("attempt has already been launched or needs reconciliation")
            for scope_id in task.scope_ids:
                scope_record = await self.state.get(space, keys.scope_key(scope_id))
                grant = MissionScope.model_validate(scope_record.value) if scope_record else None
                if (
                    grant is None
                    or not grant.live
                    or (grant.expires_at is not None and grant.expires_at <= now)
                ):
                    raise ValueError("launch authorization expired or was revoked")
            assigned, context_keys = await assign_context(self.state, space, task, now=now)
            dispatch = await self.state.get(space, records.dispatch_key(attempt.dispatch_id))
            if dispatch is None:
                raise ValueError("launch lost its approved dispatch")
            return MissionCommit(
                records=(attempt.model_copy(update={"launch_claimed": True}), *assigned),
                extra=(
                    MissionWrite(
                        dispatch.key,
                        {
                            **dispatch.value,
                            "status": DispatchStatus.RUNNING.value,
                            "mission_context": list(context_keys),
                        },
                    ),
                ),
            )
        if op.kind == "mission.stage":
            return await self._stage(space, task, op)
        if op.kind == "mission.update":
            from ppma.core.mission_control.specification import update_specification

            return await update_specification(
                self.state, space, task, op.spec, now=now, ids=self.ids
            )
        if op.kind == "mission.review_failed":
            from ppma.core.mission_control.review_retry import record_review_failure

            return await record_review_failure(
                self.state, space, task, op.attempt_id or "", now=now
            )
        if op.kind == "mission.reviewed":
            from ppma.core.mission_control.settlement import settle_result

            return await settle_result(
                self.state, space, task, op.attempt_id or "", op.message_id, now=now
            )
        if op.kind == "mission.grant":
            if task.execution is wire.ExecutionCondition.STARTING:
                raise ValueError("wait for the pending start before changing authorization")
            if op.matcher is None or op.expires_at is None or op.expires_at <= now:
                raise ValueError("grant requires an explicit matcher and future expiry")
            if task.lifecycle in (
                wire.TaskLifecycle.REVOKED,
                wire.TaskLifecycle.COMPLETED,
                wire.TaskLifecycle.FAILED,
            ):
                raise ValueError("terminal task cannot gain a new grant")
            scope_id = self.ids()
            scope = MissionScope(
                scope_id=scope_id,
                task_id=task.task_id,
                owner_epoch=task.owner_epoch,
                matcher=op.matcher,
                expires_at=op.expires_at,
                granted_decision_id="owner:" + scope_id,
                created_at=now,
            )
            return MissionCommit(
                records=(
                    scope,
                    task.model_copy(
                        update={
                            "scope_ids": (*task.scope_ids, scope_id),
                            "task_revision": task.task_revision + 1,
                            "updated_at": now,
                        }
                    ),
                )
            )
        if op.kind in {"mission.extend", "mission.continue", "mission.finish"}:
            if task.watch is None:
                raise ValueError("task is not a continuing watch")
            if not op.reason.strip():
                raise ValueError("watch changes require an evidence-based reason")
            if op.kind != "mission.finish" and task.watch.until <= now:
                raise ValueError("expired watch needs a new Core task")
            if task.execution is wire.ExecutionCondition.STARTING and op.kind != "mission.finish":
                raise ValueError("wait for the pending start before changing the watch")
            original_watch = task.watch
            task = task.model_copy(update={"reasons": (*task.reasons[-15:], op.reason[:1000])})
            if op.kind == "mission.finish":
                return await self._plan(space, op.model_copy(update={"kind": "mission.revoke"}))
            if op.review_at is None:
                raise ValueError("watch change requires the next review time")
            watch = original_watch.model_copy(
                update={
                    "until": op.until or original_watch.until,
                    "review_at": op.review_at,
                }
            )
            # Re-validate, since model_copy deliberately skips Pydantic validation.
            watch = type(watch).model_validate(watch.model_dump())
            if op.kind == "mission.extend":
                from ppma.core.mission_control.watch_plans import require_live_owner, reschedule

                await require_live_owner(self.state, space, task)
                if watch.until < original_watch.until:
                    raise ValueError("extend cannot shorten the watch; finish it explicitly")
                return await reschedule(self.state, space, task, watch, now=now)
            if watch.until != original_watch.until or not now < watch.review_at <= watch.until:
                raise ValueError("continue needs a future review within the existing lifetime")
            if (
                task.lifecycle is not wire.TaskLifecycle.WAITING
                or task.execution is not wire.ExecutionCondition.STOPPED
            ):
                raise ValueError("continue requires a reviewed, stopped watch cycle")
            task = task.model_copy(update={"watch": watch, "watch_notified_revision": None})
        if op.kind in {"mission.resume", "mission.continue"}:
            if op.kind == "mission.resume" and task.lifecycle is not wire.TaskLifecycle.PAUSED:
                raise ValueError("resume requires confirmed pause")
            if task.binding is not None:
                staged = await self.state.get(space, STAGED_PREFIX + task.binding.attempt_id)
                if staged is not None and not staged.value.get("reviewed"):
                    raise ValueError("stopped attempt is still awaiting Core result review")
            dispatch = await self.state.get(
                space,
                records.dispatch_key(
                    task.binding.dispatch_id if task.binding else task.source_dispatch_id or ""
                ),
            )
            if dispatch is None:
                raise ValueError("resume envelope is unavailable")
            request = records.dispatch_request(dispatch.value)
            if (
                request is None
                or request.budget.max_cost_usd is not None
                or (request.budget.max_tokens is not None)
            ):
                raise ValueError("cannot resume an envelope with unknown remaining spend")
            if task.watch is not None:
                deadline: datetime | None = min(
                    now + timedelta(seconds=request.budget.max_wall_seconds), task.watch.until
                )
                if task.next_spec and task.next_spec.deadline_at is not None:
                    assert deadline is not None
                    deadline = min(deadline, task.next_spec.deadline_at)
            else:
                # One-shot resume keeps its old precedence: a spec update's deadline replaces
                # the original request deadline, rather than being capped by it (#170 review F3).
                deadline = (
                    task.next_spec.deadline_at
                    if task.next_spec and task.next_spec.deadline_at is not None
                    else request.deadline
                )
            if deadline is not None and deadline <= now:
                raise ValueError("mission deadline expired")
            dispatch_id = self.ids()
            clone = {
                **dispatch.value,
                "status": DispatchStatus.QUEUED.value,
                "attempt": 0,
                "mission_task_id": task.task_id,
                # The start settles whatever made an earlier prepare or resume wait (#1994).
                "mission_waiting": False,
                "summary": None,
            }
            if task.watch is not None:
                assert deadline is not None
                clone["deadline"] = min(deadline, task.watch.until).isoformat()
                clone["watch"] = task.watch.model_dump(mode="json")
                task = task.model_copy(update={"deadline_at": min(deadline, task.watch.until)})
            if task.next_spec:
                spec = task.next_spec
                if spec.deadline_at is not None and task.watch is None:
                    clone["deadline"] = spec.deadline_at.isoformat()
                if spec.tool_scope is not None:
                    clone["tool_scope"] = list(spec.tool_scope)
                if spec.budget_usd is not None:
                    clone["budget"] = {**dict(clone["budget"]), "max_cost_usd": spec.budget_usd}
            return await self._start(
                space,
                task,
                wire.ControlOperation.RESUME,
                dispatch_id,
                (MissionWrite(records.dispatch_key(dispatch_id), clone),),
            )
        operation = wire.ControlOperation(op.kind.removeprefix("mission."))
        if operation not in (wire.ControlOperation.PAUSE, wire.ControlOperation.REVOKE):
            raise ValueError("unsupported owner operation")
        # The lifecycle module is the one authority for what an owner control does to the pair
        # (§13.2). A terminal task, or a pause that is already pausing/paused, produces no step
        # that moves anything, so the operation is answered without a commit (#1519).
        step = lifecycle.next_step(
            task.lifecycle,
            task.execution,
            lifecycle.LifecycleAction(operation.value),
        )
        if not step.accepted or not step.changed:
            return None
        epoch = task.owner_epoch
        bound = task.binding
        attempts = tuple(
            MissionAttempt.model_validate(record.value)
            for record in await self.state.list(space, prefix=keys.ATTEMPTS_PREFIX)
            if record.value.get("task_id") == task.task_id
        )
        idle = task.execution in (
            wire.ExecutionCondition.STOPPED,
            wire.ExecutionCondition.FAILED,
        ) and not any(item.live for item in attempts)
        if bound is None and not idle and operation is wire.ControlOperation.PAUSE:
            raise ValueError("unbound task has an unreconciled execution to control")
        execution = task.execution if step.execution is None else step.execution
        changed = task.model_copy(
            update={
                "task_revision": task.task_revision + 1,
                "owner_epoch": epoch + (operation is wire.ControlOperation.REVOKE),
                "reasons": (*task.reasons[-15:], op.reason[:1000]) if op.reason else task.reasons,
                "lifecycle": step.lifecycle,
                "execution": execution,
                # The binding mirrors the execution this task runs now, exactly as the message
                # path keeps it; a revoke that unknowns a live execution must not leave the
                # binding reading ``running`` (§13.1, #1519).
                "binding": bound.model_copy(update={"status": execution})
                if bound is not None and bound.status is not execution
                else bound,
                "updated_at": now,
            }
        )
        control = MissionControl(
            control_id=self.ids(),
            message_id=self.ids(),
            task_id=task.task_id,
            operation=operation,
            request_revision=changed.task_revision,
            current_epoch=changed.owner_epoch,
            target_epoch=epoch,
            dispatch_id=bound.dispatch_id
            if bound is not None and operation is wire.ControlOperation.PAUSE
            else None,
            attempt_id=bound.attempt_id
            if bound is not None and operation is wire.ControlOperation.PAUSE
            else None,
            target_attempts=tuple(
                record.value["attempt_id"]
                for record in await self.state.list(space, prefix=keys.ATTEMPTS_PREFIX)
                if record.value.get("task_id") == task.task_id
                and record.value.get("owner_epoch") == epoch
            ),
            commit_ref="mission.control:" + self.ids(),
            created_at=now,
            updated_at=now,
        )
        changed = changed.model_copy(update={"last_control_id": control.control_id})
        withdrawn = []
        wakes: tuple[MissionWrite, ...] = ()
        if operation is wire.ControlOperation.REVOKE:
            for record in await self.state.list(space, prefix=keys.ROUTES_PREFIX):
                try:
                    route = parse_mission_record(record.key, record.value)
                except ValueError:
                    # Mission state deliberately retains unreadable records; one must not stop
                    # this revocation or every other watch in the poll (#170 review F19).
                    logger.warning("unreadable mission route %s skipped by revoke", record.key)
                    continue
                if route is not None and getattr(route, "task_id", None) == task.task_id:
                    withdrawn.append(
                        route.model_copy(
                            update={
                                "state": wire.RouteState.RETIRED,
                                "retired_at": now,
                                "retired_cause": "owner revoke",
                            }
                        )
                    )
            for record in await self.state.list(space, prefix=keys.SCOPES_PREFIX):
                try:
                    grant = MissionScope.model_validate(record.value)
                except ValidationError:
                    logger.warning("unreadable mission scope %s skipped by revoke", record.key)
                    continue
                if grant.task_id == task.task_id:
                    withdrawn.append(grant.model_copy(update={"revoked_at": now}))
            pending, wakes = await return_backlog(
                self.state, space, task.task_id, now=now, wake_id=self.ids()
            )
            withdrawn.extend(pending)
        if bound is None and idle:
            # No execution can receive a pair-scoped pause or prove an empty remote stop.
            # Core settles this owner authorization itself, in the same provenance-bearing
            # commit as revocation, backlog return and safe lock release; never invent a pair.
            step = lifecycle.next_step(
                task.lifecycle,
                wire.ExecutionCondition.STOPPED,
                lifecycle.LifecycleAction(operation.value),
            )
            if not step.accepted:
                raise ValueError(step.reason)
            changed = changed.model_copy(
                update={
                    "lifecycle": step.lifecycle,
                    "execution": step.execution,
                    "resource_locks": (),
                }
            )
            return MissionCommit(
                records=(
                    changed,
                    control.model_copy(update={"state": ControlState.STOPPED}),
                    *withdrawn,
                ),
                extra=wakes,
                deletes=tuple(
                    record.key
                    for record in await self.state.list(space, prefix=keys.LOCKS_PREFIX)
                    if record.value.get("task_id") == task.task_id
                ),
            )
        if (
            task.managed
            and bound is not None
            and attempts
            and not any(item.launch_claimed and item.live for item in attempts)
        ):
            # Every launch first commits a claim in this CAS order. No claim is affirmative
            # evidence that this authorization never created an external execution.
            settled = lifecycle.next_step(
                task.lifecycle,
                wire.ExecutionCondition.STOPPED,
                lifecycle.LifecycleAction(operation.value),
            )
            if not settled.accepted:
                raise ValueError(settled.reason)
            execution = execution if settled.execution is None else settled.execution
            stopped = tuple(
                item.model_copy(
                    update={"condition": wire.ExecutionCondition.STOPPED, "stop_confirmed_at": now}
                )
                for item in attempts
                if item.live
            )
            changed = changed.model_copy(
                update={
                    "lifecycle": settled.lifecycle,
                    "execution": execution,
                    "binding": bound.model_copy(update={"status": execution}),
                }
            )
            control = control.model_copy(update={"state": ControlState.STOPPED})
            return MissionCommit(
                records=(changed, control, *withdrawn, *stopped),
                extra=wakes,
                deletes=tuple(
                    record.key
                    for record in await self.state.list(space, prefix=keys.LOCKS_PREFIX)
                    if record.value.get("task_id") == task.task_id
                ),
            )
        return MissionCommit(
            records=(changed, control, *withdrawn),
            intents=(control_intent(control, changed, now),),
            extra=wakes,
        )

    async def _start(
        self,
        space: str,
        task: MissionTask,
        operation: wire.ControlOperation,
        dispatch_id: str,
        extra: tuple[MissionWrite, ...],
    ) -> MissionCommit:
        now = self.clock()
        from ppma.core.mission_control.watch_plans import require_live_owner

        await require_live_owner(self.state, space, task)
        for scope_id in task.scope_ids:
            found = await self.state.get(space, keys.scope_key(scope_id))
            try:
                grant = MissionScope.model_validate(found.value) if found else None
            except ValidationError:
                # An unreadable grant cannot authorize this launch, but failing the prepare
                # outright would refuse a watch dispatch for good, so the start waits for repair.
                logger.warning(
                    "unreadable mission grant %s blocks the start", keys.scope_key(scope_id)
                )
                raise MissionBlocked(
                    "mission grant expired or was revoked; "
                    f"unreadable grant {keys.scope_key(scope_id)}"
                ) from None
            if (
                grant is None
                or not grant.live
                or (grant.expires_at is not None and grant.expires_at <= now)
            ):
                raise ValueError("mission grant expired or was revoked")
        for record in await self.state.list(space, prefix=keys.ATTEMPTS_PREFIX):
            try:
                attempt = MissionAttempt.model_validate(record.value)
            except ValidationError:
                # An unreadable attempt may be this task's live execution, so the start waits
                # instead of failing the prepare (which would refuse a watch dispatch for good).
                # The block names the record so an owner can repair the one that freezes the space.
                logger.warning("unreadable mission attempt %s may still be running", record.key)
                raise MissionBlocked(
                    f"previous execution has not been reconciled; unreadable attempt {record.key}"
                ) from None
            if attempt.task_id == task.task_id and attempt.live:
                raise MissionBlocked("previous execution has not been reconciled")
        released: list[str] = []
        new_lock_key = keys.lock_key(keys.UNKNOWN_RESOURCE)
        for record in await self.state.list(space, prefix=keys.LOCKS_PREFIX):
            try:
                held = MissionResourceLock.model_validate(record.value)
            except ValidationError:
                # A record this code cannot read may still be held, so start waits instead of
                # aborting the whole prepare path (which would refuse a watch dispatch for good).
                # The block names the record so an owner can repair the one that freezes the space.
                logger.warning("unreadable mission lock %s may still be held", record.key)
                raise MissionBlocked(
                    "mission resources are still held by another task; "
                    f"unreadable lock {record.key}"
                ) from None
            if held.task_id == task.task_id or not keys.locks_conflict(
                held.canonical_key, keys.UNKNOWN_RESOURCE
            ):
                continue
            if (block := await self._lock_block(space, held.task_id)) is not None:
                raise MissionBlocked(block)
            # A task that can no longer be running may not keep the space-wide lock: a revoke
            # whose stop was never confirmed would otherwise block every later mission forever
            # (#1994). The new task's own lock replaces one at the same key, so that key is not
            # deleted alongside the write.
            if record.key != new_lock_key:
                released.append(record.key)
        attempt_id, control_id = self.ids(), self.ids()
        revision = task.task_revision + (operation is wire.ControlOperation.RESUME)
        binding = wire.ExecutionBinding(
            dispatch_id=dispatch_id,
            attempt_id=attempt_id,
            status=wire.ExecutionCondition.STARTING,
            status_sequence=0,
            start_revision=revision,
            capabilities=task.capabilities,
        )
        task = task.model_copy(
            update={
                "binding": binding,
                "execution": binding.status,
                "lifecycle": wire.TaskLifecycle.RUNNING,
                "task_revision": revision,
                "last_control_id": control_id,
                "updated_at": now,
                "resource_locks": (keys.UNKNOWN_RESOURCE,),
            }
        )
        attempt = MissionAttempt(
            attempt_id=attempt_id,
            task_id=task.task_id,
            dispatch_id=dispatch_id,
            owner_epoch=task.owner_epoch,
            condition=binding.status,
            start_revision=revision,
            capabilities=task.capabilities,
            created_at=now,
        )
        control = MissionControl(
            control_id=control_id,
            message_id=self.ids(),
            task_id=task.task_id,
            operation=operation,
            request_revision=revision,
            current_epoch=task.owner_epoch,
            target_epoch=task.owner_epoch,
            dispatch_id=dispatch_id,
            attempt_id=attempt_id,
            target_attempts=(attempt_id,),
            commit_ref="mission.start:" + control_id,
            created_at=now,
            updated_at=now,
        )
        lock = MissionResourceLock(
            canonical_key=keys.UNKNOWN_RESOURCE,
            task_id=task.task_id,
            owner_epoch=task.owner_epoch,
            acquired_at=now,
        )
        if operation is wire.ControlOperation.RESUME:
            from ppma.core.mission_control.worker_checkpoint import resume_worker

            extra += await resume_worker(self.state, space, dispatch_id, extra, now=now)
        return MissionCommit(
            records=(task, attempt, control, lock),
            extra=extra,
            intents=(control_intent(control, task, now),),
            deletes=tuple(released),
        )

    async def _lock_block(self, space: str, task_id: str) -> str | None:
        """The block a held lock imposes, or ``None`` when it may be released (§13.3).

        A missing task record cannot hold a resource, and a terminal lifecycle releases even when
        its execution was never confirmed stopped (#1994). A non-terminal lifecycle still blocks:
        a paused task may resume after a confirmed stop, and this start cannot rely on that stop
        to take its reservation. An unreadable record is not evidence of retirement, so it blocks
        too, naming the record an owner has to repair.
        """
        found = await self.state.get(space, keys.task_key(task_id))
        if found is None:
            return None
        try:
            owner = MissionTask.model_validate(found.value)
        except ValidationError:
            logger.warning("unreadable mission task %s may still hold a lock", found.key)
            return f"mission resources are still held by another task; unreadable task {found.key}"
        if owner.lifecycle in TERMINAL_LIFECYCLES:
            return None
        return "mission resources are still held by another task"

    async def _stage(
        self, space: str, task: MissionTask, op: MissionOperation
    ) -> MissionCommit | None:
        if op.result is None or op.attempt_id is None or op.dispatch_id is None:
            raise ValueError("staging requires a complete result and execution identity")
        found = await self.state.get(space, keys.attempt_key(op.attempt_id))
        if found is None:
            raise ValueError("unrecognized result attempt")
        attempt = MissionAttempt.model_validate(found.value)
        if (attempt.task_id, attempt.dispatch_id) != (task.task_id, op.dispatch_id):
            raise ValueError("result names another execution")
        result = RESULT_ADAPTER.validate_python(op.result)
        if result.dispatch_id != op.dispatch_id:
            raise ValueError("result dispatch mismatch")
        key = STAGED_PREFIX + op.attempt_id
        previous = await self.state.get(space, key)
        if previous is not None:
            if previous.value.get("result") != op.result:
                raise ValueError("attempt already staged a different result")
            return None
        return MissionCommit(
            extra=(
                MissionWrite(
                    key,
                    {
                        "task_id": task.task_id,
                        "dispatch_id": op.dispatch_id,
                        "attempt_id": op.attempt_id,
                        "owner_epoch": attempt.owner_epoch,
                        "result": op.result,
                        "artifacts": list(op.artifacts),
                        "reviewed": False,
                    },
                ),
            )
        )
