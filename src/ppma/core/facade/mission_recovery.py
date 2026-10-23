"""What a restart must still act on, and the one commit that acts on it (handoff §17, §18).

``survey`` is a pure read of the committed ``mission_*`` records: which attempts must be verified
IMMEDIATELY, which tasks have recorded work to resume, which send intents are still owed, which
route scans must be re-armed, and which tasks a restart deliberately will not resume, each with
its reason. ``resume`` turns exactly that survey into at most ONE ``commit_mission`` plan, so a
crash during recovery leaves either the whole recovery or none of it.

Three rules shape both halves:

* An attempt the records show as active, pausing, or revoked-but-unconfirmed is inspected at once
  (§17 step 2). No liveness window is waited out and no new run is started first, because a
  second start would double-execute the work (L08, R06).
* Absence of evidence is never liveness. Nothing here invents ``liveness_at``,
  ``stop_confirmed_at``, ``acked_at`` or ``reconcile_result``; an unconfirmed stop is bounded by
  the §18 constants that :mod:`ppma.core.mission_control.inputs` already owns, and an exhausted
  window blocks takeover instead of reporting a stop (L03, R08).
* Nothing here calls a model or waits on an engine. Recovery is mechanical (§21.7 I10), so a stop
  confirmation or a route commit is still reached while every engine is offline.

The one thing recovery must NOT rewrite is a route's durable scan: §17 step 4 hands the route to
the transport with its committed ``cursor``/``boundary`` intact, so ``scans`` is that hand-over
and no scan record is written here — re-arming from "now" is exactly the event loss the authorized
boundary exists to prevent.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from ppma.common.mission_protocol import (
    ControlOperation,
    ExecutionCondition,
    RouteState,
    TaskLifecycle,
)
from ppma.core.commit import Applied, MissionCommitted
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionAttempt,
    MissionControl,
    MissionOutbox,
    MissionRecord,
    MissionRoute,
    MissionScan,
    MissionScope,
    MissionTask,
    OutboxKind,
    OutboxState,
    is_supported_version,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.storage.ports.read import StateReader

__all__ = ["MissionRecovery", "MissionSurvey"]

TRIGGER = "mission.recovery"
"""The provenance trigger of the one recovery commit."""

BASIS = ("handoff-2026-10-22 §17",)
"""The document this decision's actions implement; recorded as the commit's basis."""

HELD_SEPARATOR = ": "
"""What separates a held task id from its reason inside :attr:`MissionSurvey.held`."""

_ACTIVE = frozenset(
    {
        ExecutionCondition.STARTING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.WAITING,
    }
)
"""Conditions that say an execution is recorded as live."""

_SETTLED = frozenset({ExecutionCondition.STOPPED, ExecutionCondition.FAILED})
"""Conditions that say the execution is provably over; nothing is inspected for them."""

_DELIVERING = frozenset({RouteState.COMMITTED, RouteState.INSTALLED, RouteState.ACTIVE})
"""Route states whose durable scan must still be re-armed after a restart (§17 step 4)."""

_BAND_ACTIVE = 0
_BAND_PAUSING = 1
_BAND_REVOKED = 2
_BAND_SUSPECT = 3
_BAND_STOP_DUE = 4
"""Inspection bands, in §17 step 2's stated order: active, pausing, revoked-unconfirmed."""


class MissionCommitSeam(Protocol):
    """The one mission commit path (``ppma.core.commit.Committer``, handoff §12.2)."""

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = ...,
        basis: Sequence[str] = ...,
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        """Publish one authorized mission mutation, all-or-nothing."""
        ...


@dataclass(frozen=True, slots=True)
class MissionSurvey:
    """What restart must act on, derived only from committed records.

    ``held`` entries are ``"<task id>: <reason>"`` (see :data:`HELD_SEPARATOR`): a task a restart
    refuses to resume, with the recorded reason it refuses, so a status projection can explain
    the block instead of inventing progress.
    """

    space: str
    inspect: tuple[str, ...] = ()
    """Attempt ids to inspect IMMEDIATELY, in the order a restart must pursue them."""
    resume: tuple[str, ...] = ()
    """Task ids whose recorded work must be resumed."""
    owed: tuple[str, ...] = ()
    """Outbox message ids still owed a delivery; an ACK never clears one."""
    scans: tuple[str, ...] = ()
    """Route ids whose durable scan must be re-armed, from its committed cursor."""
    held: tuple[str, ...] = ()
    """Task ids deliberately not resumed, each with its reason."""


@dataclass(frozen=True, slots=True)
class _Records:
    """One read of a space's committed mission records, split by kind (§17 step 1)."""

    tasks: tuple[MissionTask, ...]
    scopes: tuple[MissionScope, ...]
    routes: tuple[MissionRoute, ...]
    attempts: tuple[MissionAttempt, ...]
    controls: tuple[MissionControl, ...]
    outbox: tuple[MissionOutbox, ...]
    scans: tuple[MissionScan, ...]
    unreadable: tuple[tuple[str, str | None], ...]
    """``(state key, task id or None)`` of records that must not be read as absent (§18)."""


@dataclass(frozen=True, slots=True)
class _Inspection:
    """One attempt that needs verifying now, with the band that orders it."""

    attempt: MissionAttempt
    band: int


@dataclass(frozen=True, slots=True)
class _Resume:
    """One task's durable new start/resume intent (§17 step 7)."""

    task: MissionTask
    operation: ControlOperation


@dataclass(frozen=True, slots=True)
class _Plan:
    """The survey as data the commit can be rendered from."""

    inspect: tuple[_Inspection, ...]
    resume: tuple[_Resume, ...]
    owed: tuple[MissionOutbox, ...]
    scans: tuple[str, ...]
    held: tuple[tuple[str, str], ...]


class MissionRecovery:
    """The §17 restart survey and the one ordered resume commit it authorizes.

    ``committer`` is the Core's committer and ``commit`` the mission commit seam the wiring hands
    this facade; either may be passed as both. The seam is resolved once here so a recovery built
    by an older wiring (the Core committer only) still commits through ``commit_mission``.
    """

    def __init__(
        self,
        committer: MissionCommitSeam,
        state: StateReader,
        commit: MissionCommitSeam,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
    ) -> None:
        self._seam = _seam(commit, committer)
        self._state = state
        self._ids = ids
        self._clock = clock

    async def survey(self, space: str) -> MissionSurvey:
        """Read what a restart must act on; no write, no clock read that changes anything."""
        plan = _plan(await self._read(space), now=self._clock())
        return MissionSurvey(
            space=space,
            inspect=tuple(item.attempt.attempt_id for item in plan.inspect),
            resume=tuple(item.task.task_id for item in plan.resume),
            owed=tuple(record.message_id for record in plan.owed),
            scans=plan.scans,
            held=tuple(f"{task_id}{HELD_SEPARATOR}{reason}" for task_id, reason in plan.held),
        )

    async def resume(self, space: str) -> Handled:
        """Commit the recovery actions §17 requires, in ONE mission commit, and report it.

        The space version is read before the survey and passed as the commit's CAS token, and
        every task about to be resumed is re-read first: a task whose ``owner_epoch`` moved while
        recovery ran is dropped rather than started under a stale owner (§17 step 7, R11). With
        nothing left to record, no commit is made at all.
        """
        version = await self._state.version(space)
        now = self._clock()
        plan = _plan(await self._read(space), now=now)
        resumes = await self._revalidated(space, plan.resume)
        controls = _controls(resumes, now=now, ids=self._ids)
        attempts = _rearmed(plan, now=now)
        intents = (*_rearmed_owed(plan.owed, now=now), *(intent for _, intent in controls))
        if not (attempts or intents):
            return _handled(version, self._ids())
        plan_commit = MissionCommit(
            records=(*attempts, *(control for control, _ in controls)),
            intents=intents,
        )
        committed = await self._seam.commit_mission(
            space,
            plan_commit,
            trigger=TRIGGER,
            basis=BASIS,
            expected_version=version,
        )
        return _handled(committed.version, self._ids())

    async def _revalidated(self, space: str, resumes: tuple[_Resume, ...]) -> tuple[_Resume, ...]:
        """``resumes`` with every task whose recorded owner changed since the survey dropped."""
        if not resumes:
            return ()
        owners = {
            record.key: record.value.get("owner_epoch")
            for record in await self._state.list(space, prefix=keys.TASKS_PREFIX)
        }
        return tuple(
            item
            for item in resumes
            if owners.get(keys.task_key(item.task.task_id)) == item.task.owner_epoch
        )

    async def _read(self, space: str) -> _Records:
        """Read every committed mission record, keeping an unreadable one visible (§18)."""
        tasks: list[MissionTask] = []
        scopes: list[MissionScope] = []
        routes: list[MissionRoute] = []
        attempts: list[MissionAttempt] = []
        controls: list[MissionControl] = []
        outbox: list[MissionOutbox] = []
        scans: list[MissionScan] = []
        unreadable: list[tuple[str, str | None]] = []
        for record in await self._state.list(space, prefix=keys.MISSION_PREFIX):
            if not is_supported_version(record.value):
                unreadable.append((record.key, _raw_task_id(record.value)))
                continue
            try:
                parsed = parse_mission_record(record.key, record.value)
            except ValueError:
                # A bad record is never read as absent: it holds its task, so no lock, route or
                # budget is released on the strength of a record recovery only half understood.
                unreadable.append((record.key, _raw_task_id(record.value)))
                continue
            _bucket(parsed, tasks, scopes, routes, attempts, controls, outbox, scans)
        return _Records(
            tasks=tuple(tasks),
            scopes=tuple(scopes),
            routes=tuple(routes),
            attempts=tuple(attempts),
            controls=tuple(controls),
            outbox=tuple(outbox),
            scans=tuple(scans),
            unreadable=tuple(unreadable),
        )


def _seam(first: MissionCommitSeam, second: MissionCommitSeam) -> MissionCommitSeam:
    """The object that really publishes a mission plan: the facade's seam, else the Core's."""
    for candidate in (first, second):
        if callable(getattr(candidate, "commit_mission", None)):
            return candidate
    raise TypeError("mission recovery needs a committer with commit_mission (§12.2)")


def _bucket(
    record: MissionRecord,
    tasks: list[MissionTask],
    scopes: list[MissionScope],
    routes: list[MissionRoute],
    attempts: list[MissionAttempt],
    controls: list[MissionControl],
    outbox: list[MissionOutbox],
    scans: list[MissionScan],
) -> None:
    """File one parsed record under its kind; the other kinds are not recovery's business."""
    if isinstance(record, MissionTask):
        tasks.append(record)
    elif isinstance(record, MissionScope):
        scopes.append(record)
    elif isinstance(record, MissionRoute):
        routes.append(record)
    elif isinstance(record, MissionAttempt):
        attempts.append(record)
    elif isinstance(record, MissionControl):
        controls.append(record)
    elif isinstance(record, MissionOutbox):
        outbox.append(record)
    elif isinstance(record, MissionScan):
        scans.append(record)


def _raw_task_id(value: Mapping[str, Any]) -> str | None:
    """The task id a record claims, read raw because the record itself does not parse."""
    found = value.get("task_id")
    return found if isinstance(found, str) and found else None


def _plan(records: _Records, *, now: datetime) -> _Plan:
    """The §17 ordered survey, derived only from committed records.

    Steps 1 and 6 are reads, not writes: every kind of committed record is read once here, and an
    owed Worker review is a delivery this survey hands over (``owed``) rather than a decision a
    restart may invent. Steps 2, 3, 5 and 7 produce the recorded actions ``resume`` commits.
    """
    tasks = {task.task_id: task for task in records.tasks}
    held = _held(records, tasks, now=now)
    return _Plan(
        inspect=_inspections(records, tasks, now=now),
        resume=_resumes(records, tasks, held),
        owed=_owed(records),
        scans=_scans(records),
        held=tuple(
            (task_id, reason) for task_id in sorted(held) for reason in sorted(held[task_id])
        ),
    )


def _inspections(
    records: _Records, tasks: Mapping[str, MissionTask], *, now: datetime
) -> tuple[_Inspection, ...]:
    """Every attempt that must be verified immediately, in §17 step 2's order.

    The stable sort is by ``(band, created_at, attempt_id)``: bands follow the document's order
    (active, then pausing, then revoked-but-unconfirmed, then §18's suspect and stop-timeout
    cases), and the two recorded facts break ties so a restart reproduces the same plan.
    """
    found = [
        item
        for attempt in records.attempts
        if (item := _inspection(attempt, tasks.get(attempt.task_id), records.controls, now=now))
        is not None
    ]
    found.sort(key=lambda item: (item.band, item.attempt.created_at, item.attempt.attempt_id))
    return tuple(found)


def _inspection(
    attempt: MissionAttempt,
    task: MissionTask | None,
    controls: Sequence[MissionControl],
    *,
    now: datetime,
) -> _Inspection | None:
    """The band an attempt is inspected in, or ``None`` when nothing needs verifying.

    A settled condition needs no inspection at all; anything else is inspected now, never after a
    liveness window, because a second start before verification would double-execute the work.
    """
    if attempt.condition in _SETTLED:
        return None
    band: int | None = None
    if attempt.condition in _ACTIVE:
        band = _BAND_ACTIVE
    if (task is not None and task.lifecycle is TaskLifecycle.PAUSING) or _pause_committed(
        attempt, controls
    ):
        band = _BAND_PAUSING if band is None else min(band, _BAND_PAUSING)
    revoked = attempt.fenced or (task is not None and task.lifecycle is TaskLifecycle.REVOKED)
    if revoked and attempt.stop_confirmed_at is None:
        band = _BAND_REVOKED if band is None else min(band, _BAND_REVOKED)
    if band is None and _suspect(attempt, now=now):
        band = _BAND_SUSPECT
    if _stop_due(attempt, now=now):
        band = _BAND_STOP_DUE if band is None else min(band, _BAND_STOP_DUE)
    return None if band is None else _Inspection(attempt=attempt, band=band)


def _suspect(attempt: MissionAttempt, *, now: datetime) -> bool:
    """Whether §18's suspicion window has passed with no recorded liveness evidence.

    The anchor is a recorded fact — the attempt's own heartbeat when one exists, else when its
    record was created. No heartbeat is ever written to make this true.
    """
    anchor = attempt.liveness_at if attempt.liveness_at is not None else attempt.created_at
    return now >= inputs.liveness_window(anchor).suspect_at


def _stop_due(attempt: MissionAttempt, *, now: datetime) -> bool:
    """Whether §18's confirmation window expired and one more bounded inspection is due."""
    if attempt.stop_requested_at is None or attempt.stop_confirmed_at is not None:
        return False
    progress = inputs.stop_progress(attempt.stop_requested_at, now=now, inspects=attempt.inspects)
    return progress.action is inputs.StopAction.INSPECT


def _stop_exhausted(attempt: MissionAttempt, *, now: datetime) -> bool:
    """Whether the bounded stop pursuit is over and takeover must stay blocked (§18, L03)."""
    if attempt.stop_requested_at is None or attempt.stop_confirmed_at is not None:
        return False
    progress = inputs.stop_progress(attempt.stop_requested_at, now=now, inspects=attempt.inspects)
    return progress.action is inputs.StopAction.GIVE_UP


def _pause_committed(attempt: MissionAttempt, controls: Sequence[MissionControl]) -> bool:
    """Whether a committed pause targets this attempt's own epoch and pair (L01, L13).

    A control targeting another epoch never makes this attempt pausing, so a late or forged
    control cannot stop a new attempt or re-authorize an old one.
    """
    return any(
        control.task_id == attempt.task_id
        and control.operation is ControlOperation.PAUSE
        and control.target_epoch == attempt.owner_epoch
        and attempt.attempt_id in _targets(control)
        and not control.state.resolved
        for control in controls
    )


def _targets(control: MissionControl) -> tuple[str, ...]:
    """The attempt ids a control names, from its list or its single committed pair."""
    if control.target_attempts:
        return control.target_attempts
    return (control.attempt_id,) if control.attempt_id else ()


def _held(
    records: _Records, tasks: Mapping[str, MissionTask], *, now: datetime
) -> dict[str, set[str]]:
    """Every reason a task must NOT be resumed, keyed by task id (§17 step 7, §18).

    The reasons are the document's own blocks: an execution whose end is unproven, a backend that
    cannot inspect one, an exhausted stop window, a continuing task with no checkpoint to resume
    from, a grant that no longer authorizes, a resource lock another live task holds, and a record
    recovery could not read.
    """
    blocked: dict[str, set[str]] = {}
    for task_id in _task_ids(records):
        reasons: set[str] = set()
        attempts = [item for item in records.attempts if item.task_id == task_id]
        task = tasks.get(task_id)
        if task_id not in tasks:
            reasons.add("no committed task record")
        for attempt in attempts:
            if attempt.condition is ExecutionCondition.UNKNOWN and not attempt.capabilities.inspect:
                reasons.add("execution unconfirmed and no inspect backend")
            if attempt.condition not in _SETTLED and attempt.stop_confirmed_at is None:
                reasons.add("execution not confirmed unable to continue")
            if _stop_exhausted(attempt, now=now):
                reasons.add("stop unconfirmed after the bounded inspections")
        if task is not None:
            if task.startable and task.checkpoint_ref is None:
                reasons.add("no checkpoint to resume a continuing task from")
            if not _scopes_valid(task, records.scopes, now=now):
                reasons.add("scope or grant no longer authorizes a start")
            if _lock_conflict(task, tasks):
                reasons.add("a resource lock is held by another live task")
        if any(key_task == task_id for key_task in _unreadable_tasks(records)):
            reasons.add("a mission record is unreadable")
        if reasons:
            blocked[task_id] = reasons
    return blocked


def _task_ids(records: _Records) -> tuple[str, ...]:
    """Every task id the committed records name, including ones with no task record."""
    found = {task.task_id for task in records.tasks}
    found.update(attempt.task_id for attempt in records.attempts)
    found.update(control.task_id for control in records.controls)
    found.update(record.task_id for record in records.outbox)
    found.update(scope.task_id for scope in records.scopes)
    found.update(scan.task_id for scan in records.scans)
    found.update(task_id for task_id in _unreadable_tasks(records) if task_id is not None)
    return tuple(sorted(found))


def _unreadable_tasks(records: _Records) -> tuple[str | None, ...]:
    """The task ids unreadable records name, so a bad record holds its task (§18)."""
    return tuple(task_id for _, task_id in records.unreadable)


def _scopes_valid(task: MissionTask, scopes: Sequence[MissionScope], *, now: datetime) -> bool:
    """Whether every granted scope still authorizes a start: live, and not expired (§17.7)."""
    granted = {scope.scope_id: scope for scope in scopes}
    for scope_id in task.scope_ids:
        scope = granted.get(scope_id)
        if scope is None or not scope.live:
            return False
        if scope.expires_at is not None and scope.expires_at <= now:
            return False
    return True


def _lock_conflict(task: MissionTask, tasks: Mapping[str, MissionTask]) -> bool:
    """Whether another live task holds a resource lock this task must not share (§13.3)."""
    for other in tasks.values():
        if other.task_id == task.task_id or not other.alive:
            continue
        if any(
            keys.locks_conflict(one, two)
            for one in task.resource_locks
            for two in other.resource_locks
        ):
            return True
    return False


def _resumes(
    records: _Records,
    tasks: Mapping[str, MissionTask],
    held: Mapping[str, set[str]],
) -> tuple[_Resume, ...]:
    """Tasks whose recorded work must be resumed, in §17 step 7's order.

    ``startable`` already refuses a live binding, a pausing task and a terminal one, and ``held``
    refuses everything §17 requires revalidated first; what remains is a task with a recorded
    checkpoint and a confirmed-stopped execution. A start intent still owed is re-sent under
    its own id (§17.5), never started again here.
    """
    candidates = [
        task
        for task in tasks.values()
        if task.startable
        and task.checkpoint_ref is not None
        and task.task_id not in held
        and not _start_in_flight(task, records)
    ]
    candidates.sort(key=lambda task: (task.created_at, task.task_id))
    return tuple(
        _Resume(
            task=task,
            operation=(
                ControlOperation.RESUME
                if task.lifecycle is TaskLifecycle.PAUSED
                else ControlOperation.START
            ),
        )
        for task in candidates
    )


def _start_in_flight(task: MissionTask, records: _Records) -> bool:
    """Whether a committed start/resume for this task is still owed delivery (§17.5, R02)."""
    owed_controls = {
        record.control_id
        for record in records.outbox
        if record.task_id == task.task_id
        and record.state is not OutboxState.DONE
        and record.control_id is not None
    }
    return any(
        control.control_id in owed_controls
        and control.operation in {ControlOperation.START, ControlOperation.RESUME}
        and not control.state.resolved
        for control in records.controls
    )


def _owed(records: _Records) -> tuple[MissionOutbox, ...]:
    """Every send intent still owed, in a stable ``(created_at, message_id)`` order (§17 step 5).

    ``acked`` is owed: an inbox acknowledgement says the message was taken, never processed, so
    only a verified result discharges it (§15, R03). ``blocked`` stays owed too, with its cause.
    """
    owed = [record for record in records.outbox if record.state is not OutboxState.DONE]
    owed.sort(key=lambda record: (record.created_at, record.message_id))
    return tuple(owed)


def _scans(records: _Records) -> tuple[str, ...]:
    """Route ids whose durable scan must be re-armed, in committed-boundary order (§17 step 4).

    Every route that was committed and not retired hands over again, so an install that was
    interrupted keeps its ``cursor``/``boundary`` instead of restarting from "now" and losing the
    events in between. A route with a scan record orders by that record's committed boundary; one
    whose scan was never written falls back to the boundary the route itself committed.
    """
    scans = {scan.route_id: scan for scan in records.scans}
    routes = [route for route in records.routes if route.state in _DELIVERING]
    routes.sort(key=lambda route: (_boundary_of(route, scans), route.route_id))
    return tuple(route.route_id for route in routes)


def _boundary_of(route: MissionRoute, scans: Mapping[str, MissionScan]) -> int:
    """The authorized sequence boundary a route's scan re-arms from, never a fresh ledger head."""
    scan = scans.get(route.route_id)
    return scan.boundary if scan is not None else route.start_sequence


def _rearmed(plan: _Plan, *, now: datetime) -> tuple[MissionAttempt, ...]:
    """The attempts whose bounded stop pursuit records one more inspection (§18, L03).

    Only the count and the next deadline change: the condition, the heartbeat, the confirmation
    and the reconcile result are never touched, because recovery has verified nothing yet.
    """
    rearmed: list[MissionAttempt] = []
    for item in plan.inspect:
        attempt = item.attempt
        if not _stop_due(attempt, now=now):
            continue
        rearmed.append(
            attempt.model_copy(
                update={
                    "inspects": min(attempt.inspects + 1, inputs.MAX_INSPECTS),
                    "stop_deadline_at": now + timedelta(seconds=inputs.INSPECT_INTERVAL_SECONDS),
                }
            )
        )
    return tuple(rearmed)


def _rearmed_owed(owed: Sequence[MissionOutbox], *, now: datetime) -> tuple[MissionOutbox, ...]:
    """The owed intents a restart re-arms NOW, under their own message id (§17 step 5, R02).

    A ``sent`` or ``acked`` intent becomes ``pending`` again so the same id is re-sent and the
    receiver deduplicates it; ``sent_at``/``acked_at`` are history and stay. A ``blocked`` intent
    is deliberately not re-armed: its refusal was not retryable.
    """
    rearmed: list[MissionOutbox] = []
    for record in owed:
        if record.state is OutboxState.BLOCKED:
            continue
        rearmed.append(
            record.model_copy(
                update={
                    "state": OutboxState.PENDING,
                    "next_due_at": now,
                    "blocked_cause": None,
                }
            )
        )
    return tuple(rearmed)


def _controls(
    resumes: Sequence[_Resume], *, now: datetime, ids: Callable[[], str]
) -> tuple[tuple[MissionControl, MissionOutbox], ...]:
    """One committed control and its durable send intent per resumable task (§17 step 7).

    The intent is committed WITH the control in the same recovery commit, so a crash before the
    send re-sends the same message id instead of losing the start (§17's state+outbox row).
    """
    built: list[tuple[MissionControl, MissionOutbox]] = []
    for item in resumes:
        control_id = ids()
        message_id = ids()
        control = MissionControl(
            control_id=control_id,
            message_id=message_id,
            task_id=item.task.task_id,
            operation=item.operation,
            request_revision=item.task.task_revision,
            current_epoch=item.task.owner_epoch,
            target_epoch=item.task.owner_epoch,
            commit_ref=f"{TRIGGER}:{item.task.task_id}",
            state=ControlState.COMMITTED,
            created_at=now,
            updated_at=now,
        )
        built.append((control, _intent(control, message_id=message_id)))
    return tuple(built)


def _intent(control: MissionControl, *, message_id: str) -> MissionOutbox:
    """The durable send intent for one recovery control; ``body`` is its own wire rendering."""
    body: dict[str, Any] = {
        "type": "task.control",
        "message_id": message_id,
        "control_id": control.control_id,
        "task_id": control.task_id,
        "operation": control.operation.value,
        "request_revision": control.request_revision,
        "owner_epoch": control.target_epoch,
        "commit_ref": control.commit_ref,
    }
    return MissionOutbox(
        message_id=message_id,
        task_id=control.task_id,
        kind=OutboxKind.CONTROL,
        body=body,
        body_hash=_body_hash(body),
        owner_epoch=control.target_epoch,
        control_id=control.control_id,
        created_at=control.created_at,
        updated_at=control.updated_at,
    )


def _body_hash(body: Mapping[str, Any]) -> str:
    """The stable hash of a send intent's body, so a changed body is visible as a change."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _handled(version: int, decision_id: str) -> Handled:
    """The outcome of one mechanical recovery step: a NOOP decision over what was committed."""
    return Handled(
        decision=ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.NOOP,
            rationale="mission restart recovery: §17 ordered survey and resume",
            basis=(),
        ),
        applied=Applied(version=version, commands=(), events=()),
    )
