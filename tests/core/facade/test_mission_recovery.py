"""``core.facade.mission_recovery``: the §17 restart survey and its one ordered resume commit.

Every test drives the real module over real in-memory storage and, where the commit itself is
under test, the real ``Committer``. No model is reachable from recovery and none is started: it is
mechanical (§21.7 I10), so an unconfirmed stop is still pursued while every engine is offline.

Three claims shape the suite. A survey is a pure read, so it is asserted against unchanged state
versions. Recovery never invents evidence, so the committed attempt records are asserted field by
field against the seeded ones. Races (an owner epoch that moves while recovery runs) are expressed
with ``asyncio.Event`` barriers, never with a sleep.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.common.mission_protocol import (
    ControlOperation,
    CoreToMission,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    ExecutionStatusPayload,
    MatchClause,
    MissionMatcher,
    MissionToCore,
    RouteState,
    TaskControlPayload,
    TaskLifecycle,
    body_digest,
    parse_mission_message,
)
from ppma.core.commit import Committer, MissionCommitted
from ppma.core.decisions import DecisionKind, StaleDecision
from ppma.core.facade import mission_recovery
from ppma.core.facade.mission_recovery import MissionRecovery, MissionSurvey
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionAttempt,
    MissionControl,
    MissionOutbox,
    MissionRecord,
    MissionResourceLock,
    MissionRoute,
    MissionScan,
    MissionScope,
    MissionTask,
    OutboxKind,
    OutboxState,
    key_of,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.triggers import MissionMessageTrigger, is_model_free
from ppma.storage.adapters.memory import InMemoryStateStore, in_memory_storage
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import StateChange
from ppma_contracts.ids import new_ulid

SPACE = "me"
NOW = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
"""One fixed instant: every seeded record is created at or before it, so no window ever elapses."""


# ------------------------------------------------------------------ builders


def _uid(tag: str) -> str:
    """A deterministic ULID-shaped id for one fixture tag: 26 Crockford base32 characters.

    ``ExecutionBinding`` requires the protocol's ULID pair, so an attempt's pair is derived from
    the same tag its record is built from and the two always name each other.
    """
    return "0" + hashlib.sha256(tag.encode()).hexdigest().upper()[:25]


def _matcher() -> MissionMatcher:
    return MissionMatcher(clauses=(MatchClause(app="code", event_type="code.ci_finished"),))


def _binding(
    attempt_tag: str,
    *,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
) -> ExecutionBinding:
    return ExecutionBinding(
        dispatch_id=_uid(f"dispatch-{attempt_tag}"),
        attempt_id=_uid(attempt_tag),
        status=status,
        status_sequence=2,
        start_revision=1,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
    )


def _task(
    task_id: str,
    *,
    lifecycle: TaskLifecycle = TaskLifecycle.READY,
    execution: ExecutionCondition = ExecutionCondition.STOPPED,
    epoch: int = 1,
    binding: ExecutionBinding | None = None,
    checkpoint_ref: str | None = None,
    scope_ids: tuple[str, ...] = (),
    resource_locks: tuple[str, ...] = (),
    deadline_at: datetime | None = None,
    at: datetime = NOW,
) -> MissionTask:
    """One committed task record; ``READY`` with a checkpoint and no locks is resumable."""
    return MissionTask(
        task_id=task_id,
        space=SPACE,
        work_key=f"code://repo/A/pull/{task_id}",
        worker_key="worker-1",
        partition="code/repo=A/claude",
        task_revision=1,
        owner_epoch=epoch,
        lifecycle=lifecycle,
        execution=execution,
        binding=binding,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        scope_ids=scope_ids,
        resource_locks=resource_locks,
        checkpoint_ref=checkpoint_ref,
        deadline_at=deadline_at,
        created_at=at,
        updated_at=at,
    )


def _resumable(tag: str, **kwargs: Any) -> MissionTask:
    """A resumable task whose id the wire can carry.

    Recovery's start names the task in a ``task.control``, and that message requires a ULID, so a
    task this restart will start is keyed by :func:`_uid` rather than by its fixture tag.
    """
    return _task(_uid(tag), checkpoint_ref=f"cp-{tag}", **kwargs)


def _attempt(
    tag: str,
    task_id: str,
    condition: ExecutionCondition,
    *,
    fenced: bool = False,
    liveness_at: datetime | None = None,
    stop_requested_at: datetime | None = None,
    stop_confirmed_at: datetime | None = None,
    stop_deadline_at: datetime | None = None,
    inspects: int = 0,
    at: datetime = NOW,
) -> MissionAttempt:
    """One recorded execution attempt, with no fabricated liveness unless a test seeds it."""
    return MissionAttempt(
        attempt_id=_uid(tag),
        task_id=task_id,
        dispatch_id=_uid(f"dispatch-{tag}"),
        owner_epoch=1,
        condition=condition,
        status_sequence=2,
        start_revision=1,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        handle_ref=f"handle-{tag}",
        liveness_at=liveness_at,
        stop_requested_at=stop_requested_at,
        stop_confirmed_at=stop_confirmed_at,
        stop_deadline_at=stop_deadline_at,
        inspects=inspects,
        fenced=fenced,
        created_at=at,
    )


def _outbox(
    message_id: str,
    *,
    task_id: str = "task-1",
    state: OutboxState = OutboxState.PENDING,
    kind: OutboxKind = OutboxKind.CONTROL,
    control_id: str | None = None,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    attempts: int = 0,
    next_due_at: datetime | None = None,
    sent_at: datetime | None = None,
    acked_at: datetime | None = None,
    blocked_cause: str | None = None,
    at: datetime = NOW,
) -> MissionOutbox:
    body: dict[str, Any] = {"type": "task.control", "message_id": message_id}
    return MissionOutbox(
        message_id=message_id,
        task_id=task_id,
        kind=kind,
        body=body,
        body_hash=hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(),
        owner_epoch=1,
        control_id=control_id,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        state=state,
        attempts=attempts,
        next_due_at=next_due_at,
        sent_at=sent_at,
        acked_at=acked_at,
        blocked_cause=blocked_cause,
        created_at=at,
        updated_at=at,
    )


def _control(
    control_id: str,
    message_id: str,
    *,
    task_id: str = "task-1",
    operation: ControlOperation = ControlOperation.START,
    at: datetime = NOW,
) -> MissionControl:
    """One committed control, already handed its own send intent by the same commit."""
    return MissionControl(
        control_id=control_id,
        message_id=message_id,
        task_id=task_id,
        operation=operation,
        request_revision=1,
        current_epoch=1,
        target_epoch=1,
        commit_ref=f"commit:{control_id}",
        state=ControlState.COMMITTED,
        created_at=at,
        updated_at=at,
    )


def _route(
    route_id: str,
    task_id: str,
    *,
    state: RouteState = RouteState.ACTIVE,
    start_sequence: int = 80,
    expires_at: datetime | None = None,
) -> MissionRoute:
    return MissionRoute(
        route_id=route_id,
        task_id=task_id,
        scope_id="scope-1",
        owner_epoch=1,
        route_revision=1,
        matcher=_matcher(),
        reason="watch this pull request's CI",
        state=state,
        start_sequence=start_sequence,
        expires_at=expires_at,
        installed_at=NOW,
        activated_at=NOW,
        created_at=NOW,
    )


def _scan(route_id: str, task_id: str, *, boundary: int = 80, cursor: int = 85) -> MissionScan:
    return MissionScan(
        route_id=route_id,
        task_id=task_id,
        route_revision=1,
        boundary=boundary,
        cursor=cursor,
        live_joined=True,
        updated_at=NOW,
    )


def _lock(canonical_key: str, task_id: str) -> MissionResourceLock:
    """One Core-owned business mutex held by ``task_id`` (§13.3)."""
    return MissionResourceLock(
        canonical_key=canonical_key,
        task_id=task_id,
        owner_epoch=1,
        acquired_at=NOW,
    )


def _scope(
    scope_id: str,
    task_id: str,
    *,
    expires_at: datetime | None = None,
    revoked_at: datetime | None = None,
) -> MissionScope:
    return MissionScope(
        scope_id=scope_id,
        task_id=task_id,
        owner_epoch=1,
        matcher=_matcher(),
        granted_decision_id="decision-1",
        expires_at=expires_at,
        revoked_at=revoked_at,
        created_at=NOW,
    )


# ------------------------------------------------------------------ harness


def _provenance(at: datetime = NOW) -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=at)


_ID_SEED = "01JGF7V3B6Q0K3M5N7P9R1T2V4"


class _Ids:
    """Deterministic ULIDs, one per call, so a commit's own ids stay assertable.

    A recovery control binds a real execution pair, and the wire types require a ULID there, so
    the source has to mint them exactly as ``new_ulid`` does rather than free-form labels.
    """

    def __init__(self) -> None:
        self._calls = 0

    def __call__(self) -> str:
        self._calls += 1
        return f"{_ID_SEED[:-3]}{self._calls:03d}"


class _Seam:
    """A recording ``commit_mission`` seam that may delegate to the real ``Committer``."""

    def __init__(self, delegate: Committer | None = None) -> None:
        self.plans: list[MissionCommit] = []
        self.spaces: list[str] = []
        self.triggers: list[str] = []
        self.basis: list[tuple[str, ...]] = []
        self.expected: list[int | None] = []
        self._delegate = delegate

    @property
    def commits(self) -> int:
        return len(self.plans)

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = "epistemic.commit",
        basis: Sequence[str] = (),
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        self.plans.append(plan)
        self.spaces.append(space)
        self.triggers.append(trigger)
        self.basis.append(tuple(basis))
        self.expected.append(expected_version)
        if self._delegate is None:
            return MissionCommitted(version=(expected_version or 0) + 1, boundary=None, records=())
        return await self._delegate.commit_mission(
            space,
            plan,
            trigger=trigger,
            actor=actor,
            basis=basis,
            decision_id=decision_id,
            expected_version=expected_version,
        )


class _RacingState:
    """A ``StateReader`` that hands the test control before the first task re-read (§17.7)."""

    def __init__(
        self, inner: InMemoryStateStore, *, entered: asyncio.Event, release: asyncio.Event
    ) -> None:
        self._inner = inner
        self._entered = entered
        self._release = release
        self._raced = False

    async def get(self, space: str, key: str) -> StateRecord | None:
        return await self._inner.get(space, key)

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        if prefix == keys.TASKS_PREFIX and not self._raced:
            self._raced = True
            self._entered.set()
            await self._release.wait()
        return await self._inner.list(space, prefix=prefix)

    async def version(self, space: str) -> int:
        return await self._inner.version(space)


async def _seed(
    state: InMemoryStateStore, records: Sequence[MissionRecord], *, space: str = SPACE
) -> None:
    """Write committed mission records directly, as an already-authorized Core commit would."""
    await state.commit(
        space,
        [
            StateChange(key=key_of(record), value=record.model_dump(mode="json"))
            for record in records
        ],
        _provenance(),
    )


async def _harness(
    *records: MissionRecord,
) -> tuple[MissionRecovery, InMemoryStateStore, _Seam]:
    """Recovery over fresh in-memory storage, wired with a recording seam.

    The recorder delegates to the real ``Committer``, so a test asserting committed state sees the
    actual §12.2 write path while still counting how many mission commits recovery asked for.
    """
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    if records:
        await _seed(state, records)
    seam = _Seam(Committer(ledger, state, clock=lambda: NOW))
    return MissionRecovery(seam, state, seam, ids=_Ids(), clock=lambda: NOW), state, seam


async def _stored(state: InMemoryStateStore, key: str) -> dict[str, Any] | None:
    record = await state.get(SPACE, key)
    return None if record is None else dict(record.value)


async def _keys(state: InMemoryStateStore, prefix: str) -> list[str]:
    return [record.key for record in await state.list(SPACE, prefix=prefix)]


def _rearmed_attempts(plan: MissionCommit) -> list[str]:
    """The attempt ids the plan re-arms, in plan order: only a stop pursuit has a stop window.

    A start/resume commits a NEW attempt too, and that one has no stop request at all, so the
    stop window is what separates the two kinds of attempt a recovery commit writes.
    """
    return [
        record.attempt_id
        for record in plan.records
        if isinstance(record, MissionAttempt) and record.stop_requested_at is not None
    ]


# ------------------------------------------------- C: the committed start (§2, §17 step 7)


@pytest.mark.anyio
async def test_c06_a_recovery_start_is_a_deliverable_task_control() -> None:
    """A start/resume carries a NEW pair, committed with the binding before the Host delivers.

    §2's table is the rule: the Core commits the task/execution binding first, and the Host has
    nothing to execute until it is committed. So the intent's body must be a complete
    ``task.control`` message that the delivery path can parse, and the pair it names must be the
    pair the commit actually bound — an internal summary body renders as nothing at all.
    """
    # The wire requires a ULID task id, so this fixture is the one the protocol can carry.
    task_id = _uid("task-start")
    recovery, state, seam = await _harness(_task(task_id, checkpoint_ref="cp-start"))
    await recovery.resume(SPACE)

    plan = seam.plans[0]
    intent = next(record for record in plan.intents if record.kind is OutboxKind.CONTROL)
    message = parse_mission_message(dict(intent.body))
    assert isinstance(message, CoreToMission)
    assert isinstance(message.payload, TaskControlPayload)
    assert message.type == "task.control"
    assert message.space == SPACE
    assert message.task_id == task_id
    assert message.payload.operation is ControlOperation.START
    assert message.payload.control_id == intent.control_id
    assert message.message_id == intent.message_id

    # The pair on the wire is the pair the commit bound, never one invented at delivery time.
    assert message.dispatch_id == intent.dispatch_id
    assert message.attempt_id == intent.attempt_id
    pair = (message.dispatch_id, message.attempt_id)
    assert pair[0] is not None
    assert pair[1] is not None

    stored_task = await _stored(state, keys.task_key(task_id))
    assert stored_task is not None
    task = MissionTask.model_validate(stored_task)
    assert task.binding is not None
    assert (task.binding.dispatch_id, task.binding.attempt_id) == pair
    assert task.binding.status is ExecutionCondition.STARTING
    assert task.execution is ExecutionCondition.STARTING
    assert task.lifecycle is TaskLifecycle.RUNNING

    stored_attempt = await _stored(state, keys.attempt_key(pair[1]))
    assert stored_attempt is not None
    attempt = MissionAttempt.model_validate(stored_attempt)
    assert attempt.task_id == task_id
    assert attempt.dispatch_id == pair[0]
    assert attempt.condition is ExecutionCondition.STARTING
    assert attempt.owner_epoch == task.owner_epoch

    # The intent is hashed over the same bytes it delivers, so a changed body stays visible.
    assert intent.body_hash == body_digest(message)


@pytest.mark.anyio
async def test_c07_a_recovery_control_fences_the_pair_its_own_intent_names() -> None:
    """The committed control carries the pair and the targets the start commits (F16).

    A control whose pair is empty cannot be checked at egress: the recheck asks whether the task
    still runs the execution the control names, and an unnamed one always answers yes. The record
    and the intent it produces are one decision, so the control must name them too (§13.2).
    """
    task_id = _uid("task-fenced")
    recovery, state, seam = await _harness(_task(task_id, checkpoint_ref="cp-fenced"))
    await recovery.resume(SPACE)

    plan = seam.plans[0]
    intent = next(record for record in plan.intents if record.kind is OutboxKind.CONTROL)
    control_id = intent.control_id
    assert control_id is not None, "a control intent names the control it ships"
    body = await _stored(state, keys.control_key(control_id))
    assert body is not None
    control = MissionControl.model_validate(body)
    assert control.operation is ControlOperation.START
    assert (control.dispatch_id, control.attempt_id) == (intent.dispatch_id, intent.attempt_id)
    assert control.target_attempts == (intent.attempt_id,)
    # A result about that attempt is answered by a control that did target it, and no other.
    message = parse_mission_message(dict(intent.body))
    assert isinstance(message, CoreToMission)
    assert (message.dispatch_id, message.attempt_id) == (
        control.dispatch_id,
        control.attempt_id,
    )


# ------------------------------------------------------------------ L: restart survey


@pytest.mark.anyio
async def test_l01_no_fabricated_heartbeat() -> None:
    recovery, state, seam = await _harness(
        _task(
            "task-live",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-live"),
        ),
        _attempt("attempt-live", "task-live", ExecutionCondition.RUNNING),
    )
    seeded = await _stored(state, keys.attempt_key(_uid("attempt-live")))
    assert seeded is not None
    assert seeded["liveness_at"] is None

    # §17 step 2: an active attempt is inspected at once; no heartbeat is needed, and none is
    # invented to justify the inspection.
    survey = await recovery.survey(SPACE)
    assert survey.inspect == (_uid("attempt-live"),)
    assert await state.version(SPACE) == 1

    handled = await recovery.resume(SPACE)
    assert seam.commits == 0
    assert handled.decision.kind is DecisionKind.NOOP
    assert handled.applied.version == 1
    # Nothing is due, so the attempt record is byte-identical afterwards: no liveness_at, no
    # reconcile_result, no stop_confirmed_at appeared from "now".
    assert await _stored(state, keys.attempt_key(_uid("attempt-live"))) == seeded
    assert await state.version(SPACE) == 1


@pytest.mark.anyio
async def test_l02_inspect_immediately_when_active_or_unconfirmed() -> None:
    recovery, _state, _seam = await _harness(
        _task(
            "task-run",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-run"),
        ),
        _attempt("attempt-run", "task-run", ExecutionCondition.RUNNING),
        _task(
            "task-pausing",
            lifecycle=TaskLifecycle.PAUSING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("attempt-pausing", status=ExecutionCondition.UNKNOWN),
        ),
        _attempt("attempt-pausing", "task-pausing", ExecutionCondition.UNKNOWN),
        _task(
            "task-revoked",
            lifecycle=TaskLifecycle.REVOKED,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("attempt-revoked", status=ExecutionCondition.UNKNOWN),
        ),
        _attempt("attempt-revoked", "task-revoked", ExecutionCondition.UNKNOWN, fenced=True),
        _task(
            "task-settled",
            lifecycle=TaskLifecycle.COMPLETED,
            execution=ExecutionCondition.STOPPED,
            binding=_binding("attempt-settled", status=ExecutionCondition.STOPPED),
        ),
        _attempt("attempt-settled", "task-settled", ExecutionCondition.STOPPED),
    )
    # Nothing has elapsed since any record was created, so an implementation that waited out §18's
    # suspicion window before inspecting would have to return nothing here.
    window = inputs.liveness_window(NOW)
    assert window.suspect_at > NOW

    survey = await recovery.survey(SPACE)
    assert survey.inspect == (
        _uid("attempt-run"),
        _uid("attempt-pausing"),
        _uid("attempt-revoked"),
    )
    assert _uid("attempt-settled") not in survey.inspect


@pytest.mark.anyio
async def test_l03_stop_timeout_is_not_stopped() -> None:
    giveup = _attempt(
        "attempt-giveup",
        "task-giveup",
        ExecutionCondition.RUNNING,
        stop_requested_at=NOW - timedelta(seconds=inputs.STOP_CONFIRM_SECONDS),
        inspects=inputs.MAX_INSPECTS,
    )
    due = _attempt(
        "attempt-due",
        "task-due",
        ExecutionCondition.RUNNING,
        stop_requested_at=NOW - timedelta(seconds=inputs.STOP_CONFIRM_SECONDS + 15),
        inspects=1,
    )
    recovery, state, seam = await _harness(
        _task(
            "task-giveup",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-giveup"),
        ),
        giveup,
        _task(
            "task-due",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-due"),
        ),
        due,
        _outbox("msg-owed", state=OutboxState.SENT, sent_at=NOW - timedelta(seconds=5)),
    )
    seeded_giveup = await _stored(state, keys.attempt_key(_uid("attempt-giveup")))

    survey = await recovery.survey(SPACE)
    assert survey.inspect == (_uid("attempt-due"), _uid("attempt-giveup"))
    assert "task-giveup: stop unconfirmed after the bounded inspections" in survey.held
    assert "task-due: stop unconfirmed after the bounded inspections" not in survey.held
    assert survey.resume == ()

    await recovery.resume(SPACE)
    assert seam.commits == 1
    assert _rearmed_attempts(seam.plans[0]) == [_uid("attempt-due")]

    # An exhausted stop stays unconfirmed and the task stays blocked, with no attempt record
    # touched at all; the bounded inspection still due is recorded, and only its count and next
    # deadline change.
    assert await _stored(state, keys.attempt_key(_uid("attempt-giveup"))) == seeded_giveup
    after = await _stored(state, keys.attempt_key(_uid("attempt-due")))
    assert after is not None
    assert after["inspects"] == 2
    assert datetime.fromisoformat(after["stop_deadline_at"]) == NOW + timedelta(
        seconds=inputs.INSPECT_INTERVAL_SECONDS
    )
    assert after["stop_confirmed_at"] is None
    assert after["condition"] == ExecutionCondition.RUNNING.value
    assert after["liveness_at"] is None
    assert after["reconcile_result"] is None


@pytest.mark.anyio
async def test_l04_ack_is_not_processed() -> None:
    recovery, state, seam = await _harness(
        _outbox(
            "msg-acked",
            state=OutboxState.ACKED,
            attempts=2,
            sent_at=NOW - timedelta(seconds=40),
            acked_at=NOW - timedelta(seconds=35),
            at=NOW - timedelta(seconds=30),
        ),
        _outbox(
            "msg-sent",
            state=OutboxState.SENT,
            attempts=4,
            sent_at=NOW - timedelta(seconds=25),
            at=NOW - timedelta(seconds=20),
        ),
        _outbox(
            "msg-blocked",
            state=OutboxState.BLOCKED,
            blocked_cause="peer refused the message",
            at=NOW - timedelta(seconds=10),
        ),
        _outbox(
            "msg-done",
            state=OutboxState.DONE,
            sent_at=NOW - timedelta(seconds=60),
            at=NOW - timedelta(seconds=50),
        ),
    )
    survey = await recovery.survey(SPACE)
    # An ACK says an inbox took the message, never that it was processed: the intent is still owed.
    assert survey.owed == ("msg-acked", "msg-sent", "msg-blocked")

    before = await _keys(state, keys.OUTBOX_PREFIX)
    await recovery.resume(SPACE)
    assert seam.commits == 1
    plan = seam.plans[0]
    assert plan.receipt is None
    assert [record.message_id for record in plan.intents] == ["msg-acked", "msg-sent"]
    assert plan.deletes == ()
    assert await _keys(state, keys.OUTBOX_PREFIX) == before

    acked = await _stored(state, keys.outbox_key("msg-acked"))
    assert acked is not None
    assert acked["message_id"] == "msg-acked"
    assert acked["state"] == OutboxState.PENDING.value
    assert datetime.fromisoformat(acked["next_due_at"]) == NOW
    assert acked["acked_at"] is not None
    assert acked["sent_at"] is not None

    sent = await _stored(state, keys.outbox_key("msg-sent"))
    assert sent is not None
    assert sent["state"] == OutboxState.PENDING.value
    assert sent["attempts"] == 4

    blocked = await _stored(state, keys.outbox_key("msg-blocked"))
    assert blocked is not None
    assert blocked["state"] == OutboxState.BLOCKED.value
    assert blocked["blocked_cause"] == "peer refused the message"

    done = await _stored(state, keys.outbox_key("msg-done"))
    assert done is not None
    assert done["state"] == OutboxState.DONE.value


@pytest.mark.anyio
async def test_l13_recovery_order_is_stable() -> None:
    recovery, _state, _seam = await _harness(
        _task(
            "task-zi",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("z-attempt"),
        ),
        _attempt("z-attempt", "task-zi", ExecutionCondition.RUNNING),
        _task(
            "task-ai",
            lifecycle=TaskLifecycle.PAUSING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("a-attempt", status=ExecutionCondition.UNKNOWN),
        ),
        _attempt("a-attempt", "task-ai", ExecutionCondition.UNKNOWN),
        _task("task-z", checkpoint_ref="cp-z", at=NOW - timedelta(seconds=10)),
        _task("task-a", checkpoint_ref="cp-a", at=NOW - timedelta(seconds=5)),
        _task("b-task"),
        _attempt("m-attempt", "m-task", ExecutionCondition.UNKNOWN),
        _outbox(
            "z-msg", task_id="task-z", state=OutboxState.PENDING, at=NOW - timedelta(seconds=10)
        ),
        _outbox(
            "a-msg", task_id="task-a", state=OutboxState.PENDING, at=NOW - timedelta(seconds=5)
        ),
        _route("z-route", "task-z", start_sequence=5),
        _route("a-route", "task-a", start_sequence=9),
    )
    survey = await recovery.survey(SPACE)
    assert survey.inspect == (_uid("z-attempt"), _uid("a-attempt"))
    assert survey.resume == ("task-z", "task-a")
    assert survey.owed == ("z-msg", "a-msg")
    assert survey.scans == ("z-route", "a-route")
    assert survey.held == (
        "b-task: no checkpoint to resume a continuing task from",
        "m-task: execution not confirmed unable to continue",
        "m-task: no committed task record",
        "task-ai: execution not confirmed unable to continue",
        "task-zi: execution not confirmed unable to continue",
    )
    # The order is the documented sort key, not the state keys' own (alphabetical) order, and an
    # unchanged space surveys identically a second time.
    assert list(survey.resume) != sorted(survey.resume)
    assert list(survey.owed) != sorted(survey.owed)
    assert list(survey.scans) != sorted(survey.scans)
    assert await recovery.survey(SPACE) == survey


@pytest.mark.anyio
async def test_l14_an_expired_route_is_not_rearmed_but_stays_committed() -> None:
    recovery, state, seam = await _harness(
        _task("task-live"),
        _task("task-lapsed"),
        _route("live-route", "task-live", expires_at=NOW + timedelta(hours=1)),
        _route("lapsed-route", "task-lapsed", expires_at=NOW - timedelta(hours=1)),
    )
    survey = await recovery.survey(SPACE)

    # A subscription may not outlive the grant that authorized it, so a route whose expiry has
    # passed is not handed back for another delivery scan (§10.1).
    assert survey.scans == ("live-route",)
    # Recovery does not rewrite the record either: retiring an expired route is the Mission's
    # call, and a survey that deleted it would take that decision away from it.
    lapsed = await _stored(state, keys.route_key("lapsed-route"))
    assert lapsed is not None
    assert lapsed["state"] == RouteState.ACTIVE.value
    # A survey is a pure read, so nothing was committed.
    assert seam.commits == 0


# ------------------------------------------------------------------ R: resume


@pytest.mark.anyio
async def test_r07_owed_is_not_dropped() -> None:
    recovery, state, seam = await _harness(
        _outbox(
            "msg-future",
            state=OutboxState.PENDING,
            next_due_at=NOW + timedelta(hours=1),
            at=NOW - timedelta(seconds=40),
        ),
        _outbox(
            "msg-acked",
            state=OutboxState.ACKED,
            attempts=1,
            acked_at=NOW - timedelta(seconds=30),
            at=NOW - timedelta(seconds=35),
        ),
        _outbox(
            "msg-retried",
            state=OutboxState.SENT,
            attempts=6,
            sent_at=NOW - timedelta(seconds=20),
            at=NOW - timedelta(seconds=25),
        ),
        _outbox(
            "msg-blocked",
            state=OutboxState.BLOCKED,
            blocked_cause="peer offline",
            at=NOW - timedelta(seconds=10),
        ),
        _outbox("msg-done", state=OutboxState.DONE, at=NOW - timedelta(seconds=50)),
    )
    survey = await recovery.survey(SPACE)
    assert survey.owed == ("msg-future", "msg-acked", "msg-retried", "msg-blocked")
    assert survey.resume == ()

    before = await _keys(state, keys.OUTBOX_PREFIX)
    await recovery.resume(SPACE)
    # Nothing owed was dropped or re-keyed, and a not-yet-due intent is re-armed now rather than
    # waiting for its old deadline: a restart restores the outbox, it never resets it.
    assert await _keys(state, keys.OUTBOX_PREFIX) == before
    assert seam.commits == 1
    plan = seam.plans[0]
    assert [record.message_id for record in plan.intents] == [
        "msg-future",
        "msg-acked",
        "msg-retried",
    ]
    assert plan.deletes == ()

    for message_id in ("msg-future", "msg-acked", "msg-retried"):
        record = await _stored(state, keys.outbox_key(message_id))
        assert record is not None
        assert record["state"] == OutboxState.PENDING.value
        assert datetime.fromisoformat(record["next_due_at"]) == NOW
    retried = await _stored(state, keys.outbox_key("msg-retried"))
    assert retried is not None
    assert retried["attempts"] == 6
    blocked = await _stored(state, keys.outbox_key("msg-blocked"))
    assert blocked is not None
    assert blocked["state"] == OutboxState.BLOCKED.value
    assert blocked["blocked_cause"] == "peer offline"
    done = await _stored(state, keys.outbox_key("msg-done"))
    assert done is not None
    assert done["state"] == OutboxState.DONE.value


@pytest.mark.anyio
async def test_r08_resume_is_one_commit() -> None:
    recovery, state, seam = await _harness(
        _resumable("task-start", at=NOW - timedelta(seconds=20)),
        _resumable("task-resume", lifecycle=TaskLifecycle.PAUSED, at=NOW - timedelta(seconds=15)),
        _task(
            "task-live",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-live"),
        ),
        _attempt(
            "attempt-live", "task-live", ExecutionCondition.RUNNING, at=NOW - timedelta(seconds=20)
        ),
        _task(
            "task-stop",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-stop"),
        ),
        _attempt(
            "attempt-stop",
            "task-stop",
            ExecutionCondition.RUNNING,
            stop_requested_at=NOW - timedelta(seconds=inputs.STOP_CONFIRM_SECONDS + 15),
            inspects=1,
            at=NOW - timedelta(seconds=10),
        ),
        _route("route-1", "task-live", start_sequence=80),
        _scan("route-1", "task-live"),
        _outbox(
            "msg-acked",
            task_id="task-live",
            state=OutboxState.ACKED,
            acked_at=NOW - timedelta(seconds=5),
            at=NOW - timedelta(seconds=10),
        ),
    )
    survey = await recovery.survey(SPACE)
    assert survey.inspect == (_uid("attempt-live"), _uid("attempt-stop"))
    assert survey.resume == (_uid("task-start"), _uid("task-resume"))
    assert await state.version(SPACE) == 1

    handled = await recovery.resume(SPACE)
    # One commit for the whole space: the survey is not replayed as several smaller commits.
    assert seam.commits == 1
    assert seam.spaces == [SPACE]
    assert seam.triggers == [mission_recovery.TRIGGER]
    assert seam.basis == [mission_recovery.BASIS]
    assert seam.expected == [1]

    plan = seam.plans[0]
    assert plan.pins_boundary is False
    assert plan.receipt is None
    written = {write.key for write in plan.writes()}
    assert written
    # A start/resume binds the task to a NEW execution pair, so the bound task record is part of
    # the same commit: the Host has nothing to execute until that binding is committed (§2).
    assert all(
        key.startswith(
            (
                keys.ATTEMPTS_PREFIX,
                keys.TASKS_PREFIX,
                keys.CONTROLS_PREFIX,
                keys.OUTBOX_PREFIX,
            )
        )
        for key in written
    )
    # §17 step 4 hands the route's committed scan over instead of rewriting its cursor, so no
    # route or scan record is written by recovery at all.
    assert not any(key.startswith(keys.ROUTES_PREFIX) for key in written)
    assert not any(key.startswith(keys.SCANS_PREFIX) for key in written)
    assert _rearmed_attempts(plan) == [_uid("attempt-stop")]
    assert [record.operation for record in plan.records if isinstance(record, MissionControl)] == [
        ControlOperation.START,
        ControlOperation.RESUME,
    ]

    assert handled.decision.kind is DecisionKind.NOOP
    assert handled.decision.decision_id
    assert handled.applied.version == 2
    assert handled.applied.commands == ()
    assert handled.applied.events == ()


@pytest.mark.anyio
async def test_c05_resume_commits_through_the_mission_seam() -> None:
    ledger, state, _boundary = in_memory_storage(clock=lambda: NOW)
    await _seed(
        state,
        [
            _resumable("task-1"),
            _outbox("msg-1", state=OutboxState.SENT, sent_at=NOW),
        ],
    )
    committer = Committer(ledger, state, clock=lambda: NOW)
    seam = _Seam(committer)
    recovery = MissionRecovery(committer, state, seam, ids=_Ids(), clock=lambda: NOW)

    handled = await recovery.resume(SPACE)
    assert seam.commits == 1

    controls = await state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
    assert len(controls) == 1
    control = MissionControl.model_validate(controls[0].value)
    assert (control.task_id, control.operation) == (_uid("task-1"), ControlOperation.START)
    assert control.state is ControlState.COMMITTED
    assert controls[0].provenance.trigger == mission_recovery.TRIGGER
    assert controls[0].provenance.actor == "epistemic.commit"
    assert controls[0].provenance.basis == mission_recovery.BASIS

    outbox = [
        MissionOutbox.model_validate(record.value)
        for record in await state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
    ]
    assert [record.state for record in outbox] == [OutboxState.PENDING, OutboxState.PENDING]
    assert any(record.control_id == control.control_id for record in outbox)

    version = await state.version(SPACE)
    assert version == 2
    assert handled.applied.version == version


@pytest.mark.anyio
async def test_r11_owner_and_version_rechecked_before_commit() -> None:
    ledger, inner, _boundary = in_memory_storage(clock=lambda: NOW)
    await _seed(
        inner,
        [_resumable("task-1"), _resumable("task-2")],
    )
    entered = asyncio.Event()
    release = asyncio.Event()
    state = _RacingState(inner, entered=entered, release=release)
    committer = Committer(ledger, inner, clock=lambda: NOW)
    seam = _Seam(committer)
    recovery = MissionRecovery(committer, state, seam, ids=_Ids(), clock=lambda: NOW)

    # Two tasks created at the same instant are ordered by task id, so the expectation sorts too.
    assert (await recovery.survey(SPACE)).resume == tuple(sorted((_uid("task-1"), _uid("task-2"))))

    running = asyncio.create_task(recovery.resume(SPACE))
    await entered.wait()
    # The owner of task-1 moves while recovery is inside its re-read: the stale resume must be
    # dropped instead of starting the task under the previous owner epoch (R11).
    bumped = _resumable("task-1", epoch=2)
    await inner.commit(
        SPACE,
        [StateChange(key=key_of(bumped), value=bumped.model_dump(mode="json"))],
        _provenance(),
    )
    release.set()

    # The commit also carries the version read BEFORE the survey as its CAS token, so the
    # concurrent commit now makes the real seam refuse it rather than write over it.
    with pytest.raises(StaleDecision):
        await running
    assert seam.commits == 1
    assert seam.expected == [1]
    controls = [record for record in seam.plans[0].records if isinstance(record, MissionControl)]
    assert [control.task_id for control in controls] == [_uid("task-2")]
    bumped_record = await _stored(inner, keys.task_key(_uid("task-1")))
    assert bumped_record is not None
    assert bumped_record["owner_epoch"] == 2
    # All or nothing: the refused commit left no control and no send intent behind.
    assert await inner.list(SPACE, prefix=keys.CONTROLS_PREFIX) == []
    assert await inner.list(SPACE, prefix=keys.OUTBOX_PREFIX) == []


# ------------------------------------------------------------------ boundaries and I10


@pytest.mark.anyio
async def test_i10_recovery_is_model_free() -> None:
    # Recovery is mechanical: no model question, no harness import, and no engine-readiness wait,
    # so a stop confirmation still commits while every engine is offline (§21.7 I10).
    source = Path(inspect.getfile(mission_recovery)).read_text(encoding="utf-8")
    for forbidden in ("hyper_agent", "Harness", ".ask("):
        assert forbidden not in source
    assert list(inspect.signature(MissionRecovery.__init__).parameters) == [
        "self",
        "committer",
        "state",
        "commit",
        "ids",
        "clock",
    ]

    recovery, _state, seam = await _harness(
        _task(
            "task-live",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-live"),
        ),
        _attempt("attempt-live", "task-live", ExecutionCondition.RUNNING),
    )
    # The only collaborators are the commit seam, the state reader, the id source and the clock:
    # nothing reachable from the facade can ask a model.
    assert set(vars(recovery)) == {"_seam", "_state", "_ids", "_clock"}
    assert not any(hasattr(value, "ask") for value in vars(recovery).values())

    await recovery.survey(SPACE)
    await recovery.resume(SPACE)
    assert seam.commits == 0

    # The message types recovery's own path serves (an execution status, a control result) are the
    # ones the Runtime exempts from the engine-readiness wait.
    message = MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=_uid("task-live"),
        owner_epoch=1,
        task_revision=1,
        dispatch_id=_uid("dispatch-live"),
        attempt_id=_uid("attempt-live"),
        occurred_at=NOW,
        type="execution.status",
        payload=ExecutionStatusPayload(status=ExecutionCondition.STOPPED, status_sequence=3),
    )
    assert is_model_free(MissionMessageTrigger(space=SPACE, message=message)) is True


@pytest.mark.anyio
async def test_empty_space_survey_is_empty_and_writes_nothing() -> None:
    recovery, state, seam = await _harness()
    survey = await recovery.survey(SPACE)
    assert survey == MissionSurvey(space=SPACE)
    assert (survey.inspect, survey.resume, survey.owed, survey.scans, survey.held) == (
        (),
        (),
        (),
        (),
        (),
    )
    assert await state.version(SPACE) == 0
    assert await _keys(state, keys.MISSION_PREFIX) == []
    assert seam.commits == 0


@pytest.mark.anyio
async def test_empty_space_resume_makes_no_commit() -> None:
    recovery, state, seam = await _harness()
    handled = await recovery.resume(SPACE)
    assert seam.commits == 0
    assert seam.plans == []
    assert await state.version(SPACE) == 0
    assert handled.decision.kind is DecisionKind.NOOP
    assert handled.applied.version == 0
    assert handled.applied.commands == ()
    assert handled.applied.events == ()


@pytest.mark.anyio
async def test_unreadable_record_holds_its_task() -> None:
    recovery, state, seam = await _harness(_task("task-1", checkpoint_ref="cp-1"))
    bad: dict[str, Any] = {"schema_version": 99, "task_id": "task-1", "attempt_id": "attempt-bad"}
    await state.commit(
        SPACE, [StateChange(key=keys.attempt_key(_uid("attempt-bad")), value=bad)], _provenance()
    )

    survey = await recovery.survey(SPACE)
    # A record recovery cannot read is never read as absent: it holds its task (§18).
    assert survey.held == ("task-1: a mission record is unreadable",)
    assert survey.resume == ()
    assert survey.inspect == ()

    await recovery.resume(SPACE)
    assert seam.commits == 0


@pytest.mark.anyio
async def test_held_names_every_block_that_stops_a_resume() -> None:
    recovery, _state, _seam = await _harness(
        _task("task-lock-a", checkpoint_ref="cp-a", resource_locks=("code:repo/A:pr/1",)),
        _task("task-lock-b", checkpoint_ref="cp-b", resource_locks=("code:repo/A:pr/1",)),
        _task("task-expired", checkpoint_ref="cp-e", scope_ids=("scope-expired",)),
        _scope("scope-expired", "task-expired", expires_at=NOW - timedelta(seconds=1)),
        _task("task-revoked", checkpoint_ref="cp-r", scope_ids=("scope-revoked",)),
        _scope("scope-revoked", "task-revoked", revoked_at=NOW - timedelta(seconds=1)),
        _task("task-no-checkpoint"),
        _task(
            "task-unconfirmed",
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-unconfirmed"),
        ),
        _attempt("attempt-unconfirmed", "task-unconfirmed", ExecutionCondition.RUNNING),
        _attempt("attempt-missing", "task-missing", ExecutionCondition.UNKNOWN),
    )
    survey = await recovery.survey(SPACE)
    assert survey.resume == ()
    assert survey.held == (
        "task-expired: scope or grant no longer authorizes a start",
        "task-lock-a: a resource lock is held by another live task",
        "task-lock-b: a resource lock is held by another live task",
        "task-missing: execution not confirmed unable to continue",
        "task-missing: no committed task record",
        "task-no-checkpoint: no checkpoint to resume a continuing task from",
        "task-revoked: scope or grant no longer authorizes a start",
        "task-unconfirmed: execution not confirmed unable to continue",
    )


# ------------------------------------------- E: a lifetime that ran out (§17, PPMA#171)


@pytest.mark.anyio
async def test_a_restart_ends_a_task_whose_lifetime_ran_out() -> None:
    """A mission past its committed deadline is ended by the restart, with its reason recorded.

    Ending it is one commit with everything the dead mission still owned: the task's own terminal
    record, the routes it may no longer deliver on, the business mutex it held, and the send intent
    a restart would otherwise re-deliver — so no start of an expired mission is ever duplicated.
    """
    gone = _uid("task-lifetime-out")
    live = _uid("task-lifetime-live")
    recovery, state, seam = await _harness(
        _task(gone, checkpoint_ref="cp-gone", deadline_at=NOW - timedelta(seconds=1)),
        _task(live, checkpoint_ref="cp-live"),
        _lock("code:repo/A:pr/1", gone),
        _route("route-gone", gone),
        _outbox("message-gone", task_id=gone, state=OutboxState.SENT),
        _outbox("message-live", task_id=live, state=OutboxState.SENT),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == (gone,)
    assert survey.resume == (live,)
    # What the commit will block is not what the survey hands over: the intent of the mission
    # this survey reports as ended is not owed, while the live task's own still is (#1761 F5).
    assert survey.owed == ("message-live",)
    assert not any(item.startswith(f"{gone}: ") for item in survey.held)
    assert "route-gone" not in survey.scans

    await recovery.resume(SPACE)

    # One commit, and the expired task is not started by it: only the live task gets a control.
    assert seam.commits == 1
    plan = seam.plans[0]
    written = sorted(
        item.task_id
        for item in plan.intents
        if item.kind is OutboxKind.CONTROL and item.control_id is not None
    )
    assert written == [live]

    stored = await _stored(state, keys.task_key(gone))
    assert stored is not None
    ended = MissionTask.model_validate(stored)
    assert ended.lifecycle is TaskLifecycle.FAILED
    assert ended.execution is ExecutionCondition.FAILED
    assert ended.blocked_reason == mission_recovery.DEADLINE_REASON
    assert mission_recovery.DEADLINE_REASON in ended.reasons

    route = await _stored(state, keys.route_key("route-gone"))
    assert route is not None
    assert route["state"] == RouteState.RETIRED.value
    assert route["retired_cause"] == mission_recovery.DEADLINE_REASON

    assert await _stored(state, keys.lock_key("code:repo/A:pr/1")) is None
    intent = await _stored(state, keys.outbox_key("message-gone"))
    assert intent is not None
    assert intent["state"] == OutboxState.BLOCKED.value
    assert intent["blocked_cause"] == mission_recovery.DEADLINE_REASON


@pytest.mark.anyio
async def test_a_restart_holds_an_expired_task_whose_execution_is_unproven() -> None:
    """A lifetime that ran out does not end a run whose end nothing has proven (§18, L03).

    Ending it would release the mutex another live execution may still hold, so the restart says
    why it cannot end the task and leaves every record where it is.
    """
    task_id = _uid("task-lifetime-unproven")
    recovery, state, seam = await _harness(
        _task(
            task_id,
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("attempt-lifetime-unproven", status=ExecutionCondition.UNKNOWN),
            checkpoint_ref="cp-unproven",
            deadline_at=NOW - timedelta(seconds=1),
        ),
        _attempt("attempt-lifetime-unproven", task_id, ExecutionCondition.UNKNOWN),
        _lock("code:repo/A:pr/2", task_id),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    # Both reasons are kept: the deadline says why the task is no longer resumable, the
    # unconfirmed execution says why it is still where it is (#1761 F4).
    assert survey.held == (
        f"{task_id}: execution not confirmed unable to continue",
        f"{task_id}: mission deadline expired while its execution is unproven",
    )
    assert survey.resume == ()

    await recovery.resume(SPACE)
    assert seam.commits == 0
    stored = await _stored(state, keys.task_key(task_id))
    assert stored is not None
    assert MissionTask.model_validate(stored).lifecycle is TaskLifecycle.RUNNING
    assert await _stored(state, keys.lock_key("code:repo/A:pr/2")) is not None


@pytest.mark.anyio
async def test_a_held_expired_task_is_never_started_by_a_re_delivery() -> None:
    """#1761 review F6: a lifetime that ran out withholds its start even when it cannot end it.

    The expired task's execution is unproven, so this restart holds it instead of ending it. The
    start that task still owed would then be re-armed and re-sent, beginning a mission the deadline
    already forbade, so it is blocked with the deadline as its cause and is not handed over as
    owed. The stop it also owed is re-armed: that execution may still be live (§18).
    """
    task_id = _uid("task-lifetime-held")
    recovery, state, seam = await _harness(
        _task(
            task_id,
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("attempt-lifetime-held", status=ExecutionCondition.UNKNOWN),
            checkpoint_ref="cp-held",
            deadline_at=NOW - timedelta(seconds=1),
        ),
        _attempt("attempt-lifetime-held", task_id, ExecutionCondition.UNKNOWN),
        _control(
            "control-start", "message-start", task_id=task_id, operation=ControlOperation.START
        ),
        _control(
            "control-revoke", "message-revoke", task_id=task_id, operation=ControlOperation.REVOKE
        ),
        _outbox(
            "message-start",
            task_id=task_id,
            control_id="control-start",
            state=OutboxState.SENT,
            sent_at=NOW - timedelta(seconds=5),
        ),
        _outbox(
            "message-revoke",
            task_id=task_id,
            control_id="control-revoke",
            state=OutboxState.SENT,
            sent_at=NOW - timedelta(seconds=4),
        ),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    assert survey.owed == ("message-revoke",)
    assert f"{task_id}: mission deadline expired while its execution is unproven" in survey.held

    await recovery.resume(SPACE)
    assert seam.commits == 1
    written = {
        record.message_id: record.state
        for record in seam.plans[0].intents
        if record.kind is OutboxKind.CONTROL
    }
    assert written == {
        "message-start": OutboxState.BLOCKED,
        "message-revoke": OutboxState.PENDING,
    }

    start = await _stored(state, keys.outbox_key("message-start"))
    assert start is not None
    assert start["state"] == OutboxState.BLOCKED.value
    assert start["blocked_cause"] == mission_recovery.DEADLINE_REASON

    revoke = await _stored(state, keys.outbox_key("message-revoke"))
    assert revoke is not None
    assert revoke["state"] == OutboxState.PENDING.value
    assert datetime.fromisoformat(revoke["next_due_at"]) == NOW


@pytest.mark.anyio
async def test_an_unreadable_control_does_not_re_arm_its_owed_start() -> None:
    """#1761 review F7: the operation is read from the intent's message when its record is blind.

    A control record that does not parse must not read as "no operation": the intent still owes a
    start, and the restart withholds it as it withholds a readable one. A pause it also owed is
    still re-armed, because that execution may be live and only the intent says so.
    """
    task_id = _uid("task-lifetime-blind")
    paused = _outbox(
        "message-pause",
        task_id=task_id,
        control_id="control-blind-pause",
        state=OutboxState.SENT,
        sent_at=NOW - timedelta(seconds=4),
    ).model_copy(update={"body": {"type": "task.control", "payload": {"operation": "pause"}}})
    recovery, state, seam = await _harness(
        _task(
            task_id,
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.UNKNOWN,
            binding=_binding("attempt-lifetime-blind", status=ExecutionCondition.UNKNOWN),
            checkpoint_ref="cp-blind",
            deadline_at=NOW - timedelta(seconds=1),
        ),
        _attempt("attempt-lifetime-blind", task_id, ExecutionCondition.UNKNOWN),
        _outbox(
            "message-start",
            task_id=task_id,
            control_id="control-blind-start",
            state=OutboxState.SENT,
            sent_at=NOW - timedelta(seconds=5),
        ).model_copy(update={"body": {"type": "task.control", "payload": {"operation": "start"}}}),
        paused,
    )
    for control_id in ("control-blind-start", "control-blind-pause"):
        await state.commit(
            SPACE,
            [
                StateChange(
                    key=keys.control_key(control_id),
                    value={"schema_version": 99, "control_id": control_id, "task_id": task_id},
                )
            ],
            _provenance(),
        )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    assert survey.owed == ("message-pause",)
    assert f"{task_id}: mission deadline expired but a mission record is unreadable" in survey.held

    await recovery.resume(SPACE)
    assert seam.commits == 1
    written = {
        record.message_id: record.state
        for record in seam.plans[0].intents
        if record.kind is OutboxKind.CONTROL
    }
    assert written == {
        "message-start": OutboxState.BLOCKED,
        "message-pause": OutboxState.PENDING,
    }


@pytest.mark.anyio
async def test_an_unreadable_record_holds_the_expired_task_it_names() -> None:
    """#1761 review F1: an expiry it cannot prove is no expiry, whatever the deadline says.

    The readable records say the mission is over and its execution stopped, but one record for
    that same task does not parse. Ending it would release the mutex and retire the routes on the
    strength of a record recovery only half understood (§18).
    """
    task_id = _uid("task-lifetime-unreadable")
    recovery, state, seam = await _harness(
        _task(task_id, checkpoint_ref="cp-unreadable", deadline_at=NOW - timedelta(seconds=1)),
        _lock("code:repo/A:pr/9", task_id),
        _route("route-unreadable", task_id),
    )
    bad: dict[str, Any] = {"schema_version": 99, "task_id": task_id, "attempt_id": "attempt-bad"}
    await state.commit(
        SPACE, [StateChange(key=keys.attempt_key(_uid("attempt-bad")), value=bad)], _provenance()
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    assert survey.held == (
        f"{task_id}: a mission record is unreadable",
        f"{task_id}: mission deadline expired but a mission record is unreadable",
    )
    assert survey.resume == ()

    await recovery.resume(SPACE)
    assert seam.commits == 0
    assert await _stored(state, keys.lock_key("code:repo/A:pr/9")) is not None
    route = await _stored(state, keys.route_key("route-unreadable"))
    assert route is not None
    assert route["state"] == RouteState.ACTIVE.value


@pytest.mark.anyio
async def test_an_unreadable_record_naming_no_task_holds_every_expiry() -> None:
    """#1761 review F1: a record whose task id could not be read may belong to any task."""
    gone = _uid("task-lifetime-anonymous")
    recovery, state, seam = await _harness(
        _task(gone, checkpoint_ref="cp-anonymous", deadline_at=NOW - timedelta(seconds=1)),
        _lock("code:repo/A:pr/10", gone),
    )
    await state.commit(
        SPACE,
        [
            StateChange(
                key=keys.attempt_key(_uid("attempt-anonymous")), value={"schema_version": 99}
            )
        ],
        _provenance(),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    assert f"{gone}: mission deadline expired but a mission record is unreadable" in survey.held

    await recovery.resume(SPACE)
    assert seam.commits == 0
    assert await _stored(state, keys.lock_key("code:repo/A:pr/10")) is not None


@pytest.mark.anyio
async def test_an_expired_task_the_lifecycle_will_not_fail_is_held_with_its_reason() -> None:
    """#1761 review F2: a refused failure step leaves the task visible, never silently unparked.

    An already revoked task's failure is no transition — it is terminal — so nothing is written
    for it. It must still say why the survey leaves it alone instead of dropping out of every
    list the restart reports.
    """
    task_id = _uid("task-lifetime-refused")
    recovery, state, seam = await _harness(
        _task(
            task_id,
            lifecycle=TaskLifecycle.REVOKED,
            execution=ExecutionCondition.STOPPED,
            checkpoint_ref="cp-refused",
            deadline_at=NOW - timedelta(seconds=1),
        ),
        _lock("code:repo/A:pr/11", task_id),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == ()
    assert survey.held == (
        f"{task_id}: mission deadline expired but its lifecycle refused the failure step",
    )
    assert survey.resume == ()

    await recovery.resume(SPACE)
    assert seam.commits == 0
    assert await _stored(state, keys.lock_key("code:repo/A:pr/11")) is not None


@pytest.mark.anyio
async def test_a_task_is_not_held_by_a_lock_the_same_restart_releases() -> None:
    """#1761 review F3: the mutex expiry releases must not park the task waiting for it.

    The waiting task's own start is safe: the commit that deletes the expired holder's lock is the
    same commit that starts it, so leaving it parked would wait for a later, unrelated restart.
    """
    gone = _uid("task-lifetime-holder")
    waiting = _uid("task-lifetime-waiter")
    recovery, state, seam = await _harness(
        _task(
            gone,
            checkpoint_ref="cp-holder",
            resource_locks=("code:repo/A:pr/12",),
            deadline_at=NOW - timedelta(seconds=1),
        ),
        _task(waiting, checkpoint_ref="cp-waiter", resource_locks=("code:repo/A:pr/12",)),
        _lock("code:repo/A:pr/12", gone),
    )

    survey = await recovery.survey(SPACE)
    assert survey.ended == (gone,)
    assert survey.resume == (waiting,)
    assert not any(item.startswith(f"{waiting}: ") for item in survey.held)

    await recovery.resume(SPACE)
    plan = seam.plans[0]
    written = sorted(
        item.task_id
        for item in plan.intents
        if item.kind is OutboxKind.CONTROL and item.control_id is not None
    )
    assert written == [waiting]
    assert await _stored(state, keys.lock_key("code:repo/A:pr/12")) is None
