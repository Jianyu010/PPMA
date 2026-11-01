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

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from ppma.common.mission_protocol import (
    ControlOperation,
    CoreToMission,
    ExecutionBinding,
    ExecutionCondition,
    RouteState,
    TaskControlPayload,
    TaskLifecycle,
    body_digest,
)
from ppma.core.commit import Applied, MissionCommitted
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.mission_control import inputs, keys, lifecycle
from ppma.core.mission_control.consistency import Inconsistency, diagnose
from ppma.core.mission_control.lifecycle import LifecycleAction
from ppma.core.mission_control.locks import LockHolder, plan_locks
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
    is_supported_version,
    key_of,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.survey import MissionResumption, MissionSurvey
from ppma.core.records import dispatch_key
from ppma.core.workers.keys import LIVE_PREFIX, parse_worker, worker_of
from ppma.core.workers.model import WorkerRecord, WorkerStatus
from ppma.storage.ports.read import StateReader
from ppma_contracts.dispatches import DispatchStatus

__all__ = ["MissionRecovery", "MissionSurvey"]

TRIGGER = "mission.recovery"
"""The provenance trigger of the one recovery commit."""

BASIS = ("handoff-2026-10-22 §17",)
"""The document this decision's actions implement; recorded as the commit's basis."""

HELD_SEPARATOR = ": "
"""What separates a held task id from its reason inside :attr:`MissionSurvey.held`."""

DEADLINE_REASON = "mission deadline expired"
"""The cause a restart records when it ends a task whose committed lifetime ran out (PPMA#171)."""

DISAGREEMENT_REASON = "mission records disagree; its start is withheld until they are inspected"
"""The cause a restart records when it withholds a start whose records disagree (#2226 F2)."""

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
class _Records:
    """One read of a space's committed mission records, split by kind (§17 step 1)."""

    tasks: tuple[MissionTask, ...]
    scopes: tuple[MissionScope, ...]
    routes: tuple[MissionRoute, ...]
    attempts: tuple[MissionAttempt, ...]
    controls: tuple[MissionControl, ...]
    outbox: tuple[MissionOutbox, ...]
    scans: tuple[MissionScan, ...]
    locks: tuple[MissionResourceLock, ...]
    unreadable: tuple[tuple[str, str | None], ...]
    """``(state key, task id or None)`` of records that must not be read as absent (§18)."""
    dispatches: tuple[tuple[str, DispatchStatus | None], ...] = ()
    """``(dispatch id, status)`` for every dispatch the live work links to; ``None`` means the
    record could not be read, which the consistency check must not read as a stop (#1518)."""
    dispatch_tasks: tuple[tuple[str, str], ...] = ()
    """``(dispatch id, mission task id)`` for every dispatch above whose record names its task, so
    a Worker's review is found even when no attempt still names that dispatch (#2226 F14)."""
    workers: tuple[tuple[str, WorkerRecord], ...] = ()
    """``(worker key, record)`` for every Worker a task names, when it has a live record."""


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
class _Started:
    """One task's committed start/resume: the records it binds, its control and its intent."""

    task: MissionTask
    attempt: MissionAttempt
    control: MissionControl
    intent: MissionOutbox


@dataclass(frozen=True, slots=True)
class _Plan:
    """The survey as data the commit can be rendered from."""

    inspect: tuple[_Inspection, ...]
    resume: tuple[_Resume, ...]
    owed: tuple[MissionOutbox, ...]
    scans: tuple[str, ...]
    held: tuple[tuple[str, str], ...]
    ends: tuple[MissionTask, ...] = ()
    """The terminal task records that end a lifetime which ran out (§17, PPMA#171)."""
    end_records: tuple[MissionRecord, ...] = ()
    """What ending them writes besides the task: the routes it may no longer deliver on."""
    end_deletes: tuple[str, ...] = ()
    """The lock keys an ended task releases, so a dead mission holds no business mutex."""
    inconsistent: tuple[Inconsistency, ...] = ()
    """Every disagreement among the linked records observed by this survey (#1518)."""
    late_starts: Mapping[str, str] = field(default_factory=dict)
    """Owed START/RESUME intents of tasks whose lifetime ran out, ended or held, mapped to the
    reason the commit records when it blocks them: the commit blocks each of them, and the survey
    does not hand one over, so a mission past its deadline — or one whose records disagree — is
    never started by a re-delivery (PPMA#171, #1761 review F6, #2226 F2)."""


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
        commit: MissionCommitSeam | None = None,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
    ) -> None:
        self._seam = _seam(commit, committer)
        self._state = state
        self._ids = ids
        self._clock = clock

    async def survey(self, space: str) -> MissionSurvey:
        """Read what a restart must act on; no write, no clock read that changes anything.

        ``owed`` is what the survey hands over, so an intent the same survey's commit blocks is
        not owed: the start of a task whose lifetime ran out — whether that start is ended or
        held — is the re-delivery §17.5 exists to prevent (#1761 review F5, F6).
        """
        plan = _plan(await self._read(space), now=self._clock())
        ended = {task.task_id for task in plan.ends}
        return MissionSurvey(
            space=space,
            inspect=tuple(item.attempt.attempt_id for item in plan.inspect),
            resume=tuple(item.task.task_id for item in plan.resume),
            owed=tuple(
                record.message_id
                for record in plan.owed
                if record.task_id not in ended and record.message_id not in plan.late_starts
            ),
            scans=plan.scans,
            held=tuple(f"{task_id}{HELD_SEPARATOR}{reason}" for task_id, reason in plan.held),
            ended=tuple(task.task_id for task in plan.ends),
            inconsistent=tuple(
                f"{finding.code}: {finding.reason}" for finding in plan.inconsistent
            ),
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
        started = _controls(resumes, now=now, ids=self._ids)
        attempts = _rearmed(plan, now=now)
        ended = {task.task_id for task in plan.ends}
        intents = (
            *_rearmed_owed(plan.owed, now=now, ended=ended, late=plan.late_starts),
            *(item.intent for item in started),
        )
        if not (attempts or intents or plan.ends):
            return _handled(version, self._ids())
        plan_commit = MissionCommit(
            records=(
                *attempts,
                *(record for item in started for record in (item.attempt, item.task, item.control)),
                *plan.ends,
                *plan.end_records,
            ),
            intents=intents,
            deletes=plan.end_deletes,
        )
        committed = await self._seam.commit_mission(
            space,
            plan_commit,
            trigger=TRIGGER,
            basis=BASIS,
            expected_version=version,
        )
        return _handled(committed.version, self._ids())

    async def perform(self, space: str) -> MissionResumption:
        """Survey and resume in one call, so a startup has one seam and one order (§17)."""
        survey = await self.survey(space)
        applied = await self.resume(space)
        return MissionResumption(
            survey=survey,
            version=applied.applied.version,
            decision_id=applied.decision.decision_id,
        )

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
        locks: list[MissionResourceLock] = []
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
            _bucket(parsed, tasks, scopes, routes, attempts, controls, outbox, scans, locks)
        live = await self._live_workers(space)
        dispatches, dispatch_tasks = await self._dispatch_statuses(space, attempts, live)
        workers = _mission_workers(tasks, live, dispatch_tasks)
        return _Records(
            tasks=tuple(tasks),
            scopes=tuple(scopes),
            routes=tuple(routes),
            attempts=tuple(attempts),
            controls=tuple(controls),
            outbox=tuple(outbox),
            scans=tuple(scans),
            locks=tuple(locks),
            unreadable=tuple(unreadable),
            dispatches=dispatches,
            dispatch_tasks=dispatch_tasks,
            workers=workers,
        )

    async def _dispatch_statuses(
        self,
        space: str,
        attempts: Sequence[MissionAttempt],
        workers: Sequence[tuple[str, WorkerRecord]],
    ) -> tuple[tuple[tuple[str, DispatchStatus | None], ...], tuple[tuple[str, str], ...]]:
        """The status of every dispatch the live work links to, and ``None`` if unreadable.

        Only dispatches a non-retained live attempt or a live Worker names are read: those are the
        only ones the check consults, and reading every dispatch of a long-lived space on each
        restart would turn recovery into a full scan of historical work (#1518). A fenced attempt
        is retained evidence of an older epoch whose dispatch status changes no finding, and a
        binding's dispatch is read through the attempt it must name, if that attempt exists at all
        (#2226 F15).

        Each readable record also names its mission task, which the check uses to find the review a
        Worker still owes when no attempt it read names that dispatch any more (#2226 F14).
        """
        named = {attempt.dispatch_id for attempt in attempts if attempt.live and not attempt.fenced}
        named.update(worker.running for _, worker in workers if worker.running is not None)
        found: list[tuple[str, DispatchStatus | None]] = []
        owners: list[tuple[str, str]] = []
        for dispatch_id in sorted(named):
            record = await self._state.get(space, dispatch_key(dispatch_id))
            found.append((dispatch_id, None if record is None else _dispatch_status(record.value)))
            task_id = _dispatch_task(None if record is None else record.value)
            if task_id is not None:
                owners.append((dispatch_id, task_id))
        return tuple(found), tuple(owners)

    async def _live_workers(self, space: str) -> tuple[tuple[str, WorkerRecord], ...]:
        """Every live Worker record that is not idle, in key order, for the stale-``running`` check.

        The check asks a Worker through its own record, never through a task: a Worker still
        ``running`` a dispatch its mission closed is exactly the review whose task record may be
        the missing or unreadable one (#2226 F16). An unreadable Worker record is the Worker path's
        business, not recovery's: the mission check only needs to know whether a settled dispatch
        is still claimed.
        """
        found: list[tuple[str, WorkerRecord]] = []
        for record in await self._state.list(space, prefix=LIVE_PREFIX):
            key = worker_of(record.key)
            if key is None:
                continue
            try:
                worker = parse_worker(record.value)
            except ValueError:
                continue
            if worker.status is WorkerStatus.IDLE or worker.running is None:
                continue
            found.append((key, worker))
        found.sort(key=lambda item: item[0])
        return tuple(found)


def _mission_workers(
    tasks: Sequence[MissionTask],
    live: Sequence[tuple[str, WorkerRecord]],
    dispatch_tasks: Sequence[tuple[str, str]],
) -> tuple[tuple[str, WorkerRecord], ...]:
    """The live Workers the mission check asks about (#1518, #2226 F16).

    A readable task names its Worker through ``worker_key``, and a Worker whose dispatch record
    names a mission task is asked about through that record instead — including the one whose task
    record is missing or unreadable, whose stalled review nothing else would surface. Every other
    live Worker is the legacy dispatch path's business, not the mission check's.
    """
    named = {task.worker_key for task in tasks}
    claimed = dict(dispatch_tasks)
    return tuple((key, worker) for key, worker in live if key in named or worker.running in claimed)


def _seam(first: MissionCommitSeam | None, second: MissionCommitSeam) -> MissionCommitSeam:
    """The object that really publishes a mission plan: the facade's seam, else the Core's."""
    for candidate in (first, second):
        if candidate is not None and callable(getattr(candidate, "commit_mission", None)):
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
    locks: list[MissionResourceLock],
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
    elif isinstance(record, MissionResourceLock):
        locks.append(record)


def _raw_task_id(value: Mapping[str, Any]) -> str | None:
    """The task id a record claims, read raw because the record itself does not parse."""
    found = value.get("task_id")
    return found if isinstance(found, str) and found else None


def _plan(records: _Records, *, now: datetime) -> _Plan:
    """The §17 ordered survey, derived only from committed records.

    Steps 1 and 6 are reads, not writes: every kind of committed record is read once here, and an
    owed Worker review is a delivery this survey hands over (``owed``) rather than a decision a
    restart may invent. Steps 2, 3, 5 and 7 produce the recorded actions ``resume`` commits.

    A task whose committed lifetime ran out while the Core was down is ended here rather than
    resumed (§17; PPMA#171): the restart records the failure with its reason, retires what the task
    could still deliver and releases the locks it held.
    """
    tasks = {task.task_id: task for task in records.tasks}
    # The check runs first: a disagreement may hide a live attempt, so it must be able to stop
    # the expiry below before any lock is released on the strength of one of the records (#1518).
    findings = _diagnosed(records, tasks)
    holds = {finding.task_id for finding in findings if finding.holds}
    # The expiry is decided first so the holds it clears are not read as holds: a task this commit
    # ends no longer keeps a lock or a plan another task is waiting for (#1761 review F3).
    ends, blocked = _expired(records, tasks, now=now, holds=holds)
    ended = {task.task_id for task in ends}
    held = _held(records, tasks, now=now, ended=ended)
    for task_id in ended:
        held.pop(task_id, None)
    # Every reason survives: a task both unproven and parked for another reason keeps both
    # recorded, so the survey says why it is really still held (#1761 review F4).
    for task_id, reasons in blocked.items():
        held.setdefault(task_id, set()).update(reasons)
    # A disagreement that may hide a live attempt keeps the task, its locks and its budget where
    # they are, and the survey names what to inspect instead of picking one record over another.
    for finding in findings:
        if finding.holds and finding.task_id not in ended:
            held.setdefault(finding.task_id, set()).add(
                f"mission records disagree ({finding.code}); keep the task's locks and inspect "
                "its execution"
            )
    # A task whose records disagree withholds its start exactly as a task past its deadline does:
    # a re-delivered START would begin a mission the survey just said must not be started
    # (#2226 F2). The deadline reason wins where both apply, so the recorded cause stays specific.
    late = _late_starts(records, ended | set(blocked), cause=DEADLINE_REASON)
    for message_id, cause in _late_starts(
        records,
        {finding.task_id for finding in findings if finding.withholds_start} - ended,
        cause=DISAGREEMENT_REASON,
        exempt=_explained_absences(findings, records),
    ).items():
        late.setdefault(message_id, cause)
    return _Plan(
        inspect=_inspections(records, tasks, now=now),
        resume=_resumes(records, tasks, held, ended),
        owed=_owed(records),
        scans=_scans(records, now=now, ended=ended),
        held=tuple(
            (task_id, reason) for task_id in sorted(held) for reason in sorted(held[task_id])
        ),
        ends=ends,
        end_records=_retired_routes(records, ended, now=now),
        end_deletes=_held_locks(records, ended),
        inconsistent=findings,
        late_starts=late,
    )


def _explained_absences(
    findings: Sequence[Inconsistency], records: _Records
) -> set[tuple[str, str]]:
    """The ``(task id, dispatch id)`` absences a still-owed start intent explains (#2226 F7, F8).

    A live attempt whose dispatch record is not there because the intent that will create it has
    not been delivered is not a disagreement: withholding that intent would block the delivery that
    repairs the record set, so no restart could ever start the mission. Only that one intent is
    exempt — every other start the same task owes is withheld as usual.

    A task that still holds is exempt from nothing: its records already name something that may be
    running, so the missing dispatch is not the absence standing between it and a start, and
    delivering that start would run a second execution beside it (#2226 F11).
    """
    holds = {finding.task_id for finding in findings if finding.holds}
    awaiting = {
        (record.task_id, record.dispatch_id)
        for record in records.outbox
        if record.state is not OutboxState.DONE and record.dispatch_id is not None
    }
    return {
        (finding.task_id, finding.dispatch_id)
        for finding in findings
        if finding.withholds_start
        and finding.task_id not in holds
        and finding.dispatch_id is not None
        and (finding.task_id, finding.dispatch_id) in awaiting
    }


def _diagnosed(records: _Records, tasks: Mapping[str, MissionTask]) -> tuple[Inconsistency, ...]:
    """The model-free cross-record check over exactly the records this survey read (#1518)."""
    return diagnose(
        tasks=tasks,
        attempts={attempt.attempt_id: attempt for attempt in records.attempts},
        dispatches=dict(records.dispatches),
        workers=dict(records.workers),
        dispatch_tasks=dict(records.dispatch_tasks),
    )


def _dispatch_task(value: Mapping[str, Any] | None) -> str | None:
    """The mission task a dispatch record names for itself, when it names a readable one.

    The check uses it to find a Worker's review the attempts can no longer name (#2226 F14). A
    record without the field, or with one that is not a task id, names no task: the check falls back
    to the attempts, which is the only evidence a legacy record leaves.
    """
    if value is None:
        return None
    found = value.get("mission_task_id")
    return found if isinstance(found, str) and found else None


def _dispatch_status(value: Mapping[str, Any]) -> DispatchStatus | None:
    """The status a dispatch record carries, or ``None`` when it cannot be read as one.

    A record whose ``status`` is missing or unknown is treated exactly like a record that is not
    there: a dispatch that cannot prove what it is has proved nothing about the attempt.
    """
    found = value.get("status")
    if not isinstance(found, str):
        return None
    try:
        return DispatchStatus(found)
    except ValueError:
        return None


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


def _expired(
    records: _Records,
    tasks: Mapping[str, MissionTask],
    *,
    now: datetime,
    holds: Collection[str] = (),
) -> tuple[tuple[MissionTask, ...], dict[str, set[str]]]:
    """The terminal records of tasks whose committed lifetime ran out, and the ones still held.

    A task ends only when nothing about its execution is left unproven: an attempt whose end is
    unconfirmed, or a stop pursuit that gave up, keeps the task (and its locks) where it is, and
    the restart records why instead of ending a mission that may still be running (§18, L03).
    A record recovery could not read holds the task it names the same way — and one whose task id
    could not be read holds every task, because nothing says which execution it belonged to. No
    mutex, route or budget is released on the strength of a record recovery only half understood.

    The step itself comes from the lifecycle module, never from this module's own guess (§13.2),
    and a step the lifecycle refuses leaves the task held with its reason rather than dropped: an
    expired task that is neither ended nor held would otherwise still be eligible for a resume.

    ``holds`` names the tasks the cross-record check found disagreeing in a way that may hide a
    live attempt (#1518). Such a task is not ended no matter how settled its own columns look:
    ending it would release locks and retire routes on the strength of records that contradict
    each other, and the survey reports the disagreement for inspection instead.
    """
    ends: list[MissionTask] = []
    blocked: dict[str, set[str]] = {}
    unreadable = _unreadable_tasks(records)
    unknown = None in unreadable
    named = {task_id for task_id in unreadable if task_id is not None}
    by_task: dict[str, list[MissionAttempt]] = {task_id: [] for task_id in tasks}
    for attempt in records.attempts:
        by_task.setdefault(attempt.task_id, []).append(attempt)
    for task in sorted(tasks.values(), key=lambda item: (item.created_at, item.task_id)):
        if not task.alive or task.deadline_at is None or task.deadline_at > now:
            continue
        if task.task_id in named or unknown:
            blocked.setdefault(task.task_id, set()).add(
                "mission deadline expired but a mission record is unreadable"
            )
            continue
        if task.task_id in holds:
            blocked.setdefault(task.task_id, set()).add(
                "mission deadline expired while its mission records disagree"
            )
            continue
        unproven = (
            task.execution not in _SETTLED
            or any(
                attempt.condition not in _SETTLED and attempt.stop_confirmed_at is None
                for attempt in by_task[task.task_id]
            )
            or any(_stop_exhausted(attempt, now=now) for attempt in by_task[task.task_id])
        )
        if unproven:
            blocked.setdefault(task.task_id, set()).add(
                "mission deadline expired while its execution is unproven"
            )
            continue
        step = lifecycle.next_step(task.lifecycle, task.execution, LifecycleAction.FAILURE_ACCEPTED)
        if not step.accepted or not step.changed:
            blocked.setdefault(task.task_id, set()).add(
                "mission deadline expired but its lifecycle refused the failure step"
            )
            continue
        ends.append(_ended(task, step, now=now))
    return tuple(ends), blocked


def _ended(task: MissionTask, step: lifecycle.LifecycleStep, *, now: datetime) -> MissionTask:
    """The terminal record an expiring step writes, with the reason it records (§17)."""
    execution = task.execution if step.execution is None else step.execution
    binding = task.binding
    if binding is not None and binding.status is not execution:
        binding = binding.model_copy(update={"status": execution})
    return task.model_copy(
        update={
            "lifecycle": step.lifecycle,
            "execution": execution,
            "binding": binding,
            "blocked_reason": DEADLINE_REASON,
            "reasons": (*task.reasons, DEADLINE_REASON),
            "updated_at": now,
        }
    )


def _retired_routes(
    records: _Records, ended: Collection[str], *, now: datetime
) -> tuple[MissionRoute, ...]:
    """Every route an ended task could still deliver on, retired by the same commit."""
    return tuple(
        route.model_copy(
            update={
                "state": RouteState.RETIRED,
                "retired_at": now,
                "retired_cause": DEADLINE_REASON,
            }
        )
        for route in records.routes
        if route.task_id in ended and route.state in _DELIVERING
    )


def _held_locks(records: _Records, ended: Collection[str]) -> tuple[str, ...]:
    """The lock records an ended task releases: the mutex keys, never the task's own plan."""
    return tuple(key_of(lock) for lock in records.locks if lock.task_id in ended)


def _held(
    records: _Records,
    tasks: Mapping[str, MissionTask],
    *,
    now: datetime,
    ended: Collection[str] = (),
) -> dict[str, set[str]]:
    """Every reason a task must NOT be resumed, keyed by task id (§17 step 7, §18).

    The reasons are the document's own blocks: an execution whose end is unproven, a backend that
    cannot inspect one, an exhausted stop window, a continuing task with no checkpoint to resume
    from, a grant that no longer authorizes, a resource lock another live task holds, and a record
    recovery could not read. ``ended`` names the tasks this same commit ends: what they still hold
    is released by it, so it must not be read as a lock another task is waiting for.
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
            if _lock_conflict(task, tasks, records, ended=ended):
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


def _lock_conflict(
    task: MissionTask,
    tasks: Mapping[str, MissionTask],
    records: _Records,
    *,
    ended: Collection[str] = (),
) -> bool:
    """Respect committed locks and unconfirmed executions, never a revoked task's old plan.

    Revocation ends authorization, not necessarily execution. A confirmed, released revoke no
    longer conflicts through its historical resource plan, but unknown retained attempts and
    unreleased lock records still block replacement even if the current binding says stopped.
    Locks of a task this same commit ends are not held anymore: the commit releases them, so a
    waiter must not be left parked by what that commit takes away.

    Both halves — the committed lock records and the plans of tasks that still hold resources —
    become one holder set for :func:`locks.plan_locks`, so recovery asks the same all-or-nothing
    rule a start does instead of re-deriving conflicts here (#1519).
    """
    holders = [
        LockHolder(
            task_id=record.task_id,
            owner_epoch=record.owner_epoch,
            canonical_key=record.canonical_key,
        )
        for record in records.locks
        if record.task_id not in ended
    ]
    for other in tasks.values():
        if other.task_id == task.task_id or other.task_id in ended:
            continue
        unconfirmed_revoke = other.lifecycle is TaskLifecycle.REVOKED and (
            other.execution not in _SETTLED
            or any(item.task_id == other.task_id and item.live for item in records.attempts)
        )
        holds_plan = unconfirmed_revoke if other.lifecycle is TaskLifecycle.REVOKED else other.alive
        if not holds_plan:
            continue
        holders.extend(
            LockHolder(
                task_id=other.task_id,
                owner_epoch=other.owner_epoch,
                canonical_key=held,
            )
            for held in other.resource_locks
        )
    return not plan_locks(task.resource_locks, holders, task_id=task.task_id).ok


def _resumes(
    records: _Records,
    tasks: Mapping[str, MissionTask],
    held: Mapping[str, set[str]],
    ended: Collection[str],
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
        and _start_lawful(task)
        and task.checkpoint_ref is not None
        and task.task_id not in held
        and task.task_id not in ended
        and not task.managed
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


def _start_lawful(task: MissionTask) -> bool:
    """Whether the lifecycle module accepts a start/resume for this task right now (§13.1).

    ``startable`` answers a slightly different question: it refuses a live binding and a terminal
    lifecycle, but a paused task whose stop was never proven is only refused by the step itself.
    The survey asks the same authority the commit uses, so a task it lists under ``resume`` is one
    this restart will actually start (L01, L03).
    """
    paused = task.lifecycle is TaskLifecycle.PAUSED
    action = LifecycleAction.RESUME if paused else LifecycleAction.START
    step = lifecycle.next_step(task.lifecycle, task.execution, action)
    return step.accepted and step.changed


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


def _scans(records: _Records, *, now: datetime, ended: Collection[str] = ()) -> tuple[str, ...]:
    """Route ids whose durable scan must be re-armed, in committed-boundary order (§17 step 4).

    Every route that was committed, not retired and not expired hands over again, so an install
    that was interrupted keeps its ``cursor``/``boundary`` instead of restarting from "now" and
    losing the events in between. A route with a scan record orders by that record's committed
    boundary; one whose scan was never written falls back to the boundary the route itself
    committed.

    An expired route is skipped rather than re-armed: a subscription may not outlive the grant
    that authorized it, so recovery must not restart delivering events for one whose expiry has
    passed (§10.1). The record stays committed — retiring it is still the Mission's call. A route
    of a task this same restart ends is skipped too: it is retired by that commit.
    """
    scans = {scan.route_id: scan for scan in records.scans}
    routes = [
        route
        for route in records.routes
        if route.state in _DELIVERING
        and (route.expires_at is None or route.expires_at > now)
        and route.task_id not in ended
    ]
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


def _body_operation(record: MissionOutbox) -> ControlOperation | None:
    """The operation an owed intent delivers, read from the committed message it carries (§14).

    The body is the dumped ``CoreToMission`` itself, so it still says what the intent will do when
    the control record it names cannot be read (#1761 review F7).
    """
    if record.body.get("type") != "task.control":
        return None
    payload = record.body.get("payload")
    if not isinstance(payload, Mapping):
        return None
    operation = payload.get("operation")
    if not isinstance(operation, str):
        return None
    try:
        return ControlOperation(operation)
    except ValueError:
        return None


def _late_starts(
    records: _Records,
    withheld: Collection[str],
    *,
    cause: str,
    exempt: Collection[tuple[str, str | None]] = (),
) -> dict[str, str]:
    """The owed start/resume intents of a task the restart must not start, with their cause.

    Only a start or resume is withheld: a stop or pause still reaches a task whose execution may
    be live, because the restart must still be able to stop it (§18). An intent that is no control
    at all — a watch wake, say — is left alone for the same reason: it starts nothing.

    The operation is read from the control record, and from the message the intent carries when
    that record cannot be read. A control intent whose operation nothing proves is withheld too:
    an unreadable record is never read as absent, and this one could be the start of a mission
    past its deadline (#1761 review F7).

    ``exempt`` names ``(task id, dispatch id)`` pairs whose absence the block itself explains: that
    one intent is delivered, and every other start the task owes is withheld as usual (#2226 F8).
    """
    starts = {ControlOperation.START, ControlOperation.RESUME}
    operations = {control.control_id: control.operation for control in records.controls}
    late: dict[str, str] = {}
    for record in records.outbox:
        if record.task_id not in withheld or record.state is OutboxState.DONE:
            continue
        if (record.task_id, record.dispatch_id) in exempt:
            continue
        if record.kind is not OutboxKind.CONTROL:
            continue
        operation = operations.get(record.control_id) if record.control_id else None
        if operation is None:
            operation = _body_operation(record)
        if operation is None or operation in starts:
            late[record.message_id] = cause
    return late


def _rearmed_owed(
    owed: Sequence[MissionOutbox],
    *,
    now: datetime,
    ended: Collection[str] = (),
    late: Mapping[str, str],
) -> tuple[MissionOutbox, ...]:
    """The owed intents a restart re-arms NOW, under their own message id (§17 step 5, R02).

    A ``sent`` or ``acked`` intent becomes ``pending`` again so the same id is re-sent and the
    receiver deduplicates it; ``sent_at``/``acked_at`` are history and stay. A ``blocked`` intent
    is deliberately not re-armed: its refusal was not retryable. An intent owed by a task this
    same restart ends is blocked instead of re-armed, and so is a start or resume owed by a task
    whose lifetime ran out but that the restart must hold — a mission past its lifetime is never
    started by a re-delivery, whether the restart ended it or only could not (§18, PPMA#171).
    ``late`` names the rest, with the cause the block records: a start withheld because the task's
    records disagree says so, instead of blaming a deadline that never passed (#2226 F2). A start a
    previous restart blocked for exactly that reason is re-armed once nothing withholds it any
    more: that refusal asked for an inspection, not for a permanent stop, and leaving it in place
    would strand a mission whose records have since been repaired (#2226 F12).
    """
    rearmed: list[MissionOutbox] = []
    for record in owed:
        if record.state is OutboxState.BLOCKED and not _liftable(record, ended=ended, late=late):
            continue
        cause = DEADLINE_REASON if record.task_id in ended else late.get(record.message_id)
        if cause is not None:
            rearmed.append(
                record.model_copy(
                    update={
                        "state": OutboxState.BLOCKED,
                        "blocked_cause": cause,
                        "updated_at": now,
                    }
                )
            )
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


def _liftable(record: MissionOutbox, *, ended: Collection[str], late: Mapping[str, str]) -> bool:
    """Whether a ``blocked`` intent's refusal is one this restart has since lifted (#2226 F12).

    ``blocked`` is not retryable in general: a refusal says something the intent must not repeat.
    One cause is different — a start withheld because the task's records disagreed asks for an
    inspection, and once they agree the inspection has happened. The intent is re-armed only when
    nothing withholds it now: its task is not ended and it is not among ``late``. Every other cause,
    a deadline above all, outlives any repair and stays blocked.
    """
    return (
        record.blocked_cause == DISAGREEMENT_REASON
        and record.task_id not in ended
        and record.message_id not in late
    )


def _controls(
    resumes: Sequence[_Resume], *, now: datetime, ids: Callable[[], str]
) -> tuple[_Started, ...]:
    """One committed control, its send intent and the binding it starts, per resumable task.

    §2's table is explicit that a ``task.control`` start/resume carries a NEW execution pair and
    that the Core commits the task/execution binding BEFORE the Host delivers it: the Missions side
    has no pair to adopt, so a control without one could not be executed at all. Recovery therefore
    allocates the pair here and commits the attempt and the bound task with the control.

    The lifecycle module decides whether the start is lawful, exactly as it does for a message: a
    task whose pause was never confirmed stopped is refused there, and is then left out of this
    commit instead of being started a second time (L01, L03).
    """
    started: list[_Started] = []
    for item in resumes:
        task = item.task
        step = lifecycle.next_step(task.lifecycle, task.execution, _ACTION[item.operation])
        if not step.accepted or step.execution is None:
            continue
        control_id = ids()
        message_id = ids()
        dispatch_id = ids()
        attempt_id = ids()
        binding = ExecutionBinding(
            dispatch_id=dispatch_id,
            attempt_id=attempt_id,
            status=step.execution,
            status_sequence=0,
            start_revision=task.task_revision,
            capabilities=task.capabilities,
        )
        attempt = MissionAttempt(
            attempt_id=attempt_id,
            task_id=task.task_id,
            dispatch_id=dispatch_id,
            owner_epoch=task.owner_epoch,
            condition=step.execution,
            start_revision=task.task_revision,
            capabilities=task.capabilities,
            created_at=now,
        )
        bound = task.model_copy(
            update={
                "lifecycle": step.lifecycle,
                "execution": step.execution,
                "binding": binding,
                "last_control_id": control_id,
                "updated_at": now,
            }
        )
        control = MissionControl(
            control_id=control_id,
            message_id=message_id,
            task_id=task.task_id,
            operation=item.operation,
            request_revision=task.task_revision,
            current_epoch=task.owner_epoch,
            target_epoch=task.owner_epoch,
            # The control names the pair this same commit binds, so its own record fences the
            # execution it starts: egress can refuse a resume whose pair the task no longer runs,
            # and a result about that attempt is answered by a control that did target it (§13.2).
            dispatch_id=dispatch_id,
            attempt_id=attempt_id,
            target_attempts=(attempt_id,),
            commit_ref=f"{TRIGGER}:{task.task_id}",
            state=ControlState.COMMITTED,
            created_at=now,
            updated_at=now,
        )
        started.append(
            _Started(
                task=bound,
                attempt=attempt,
                control=control,
                intent=_intent(
                    control,
                    bound,
                    message_id=message_id,
                    dispatch_id=dispatch_id,
                    attempt_id=attempt_id,
                    occurred_at=now,
                ),
            )
        )
    return tuple(started)


_ACTION = {
    ControlOperation.START: LifecycleAction.START,
    ControlOperation.RESUME: LifecycleAction.RESUME,
}
"""The lifecycle action a recovery resume's operation asks for."""


def _intent(
    control: MissionControl,
    task: MissionTask,
    *,
    message_id: str,
    dispatch_id: str,
    attempt_id: str,
    occurred_at: datetime,
) -> MissionOutbox:
    """The durable send intent for one recovery control; ``body`` is the message it delivers.

    The body is the dumped ``CoreToMission`` itself, not an internal summary and not a hand-built
    dict: the delivery path renders it with ``parse_mission_message`` and refuses anything that is
    not a committed Core -> Missions message (§9, §14.3), so a partial body would be delivered as
    nothing at all. Its hash is ``body_digest`` of the same message, so the hash names the bytes
    that were delivered and a receiver can answer ``idempotency_conflict`` against it.
    """
    message = CoreToMission(
        message_id=message_id,
        space=task.space,
        task_id=control.task_id,
        owner_epoch=control.target_epoch,
        task_revision=task.task_revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=occurred_at,
        type="task.control",
        payload=TaskControlPayload(
            operation=control.operation,
            control_id=control.control_id,
            commit_ref=control.commit_ref,
        ),
    )
    return MissionOutbox(
        message_id=message_id,
        task_id=control.task_id,
        kind=OutboxKind.CONTROL,
        body=message.model_dump(mode="json"),
        body_hash=body_digest(message),
        owner_epoch=control.target_epoch,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        control_id=control.control_id,
        created_at=control.created_at,
        updated_at=control.updated_at,
    )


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
