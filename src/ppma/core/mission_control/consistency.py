"""Model-free consistency checks over linked mission records (#1518).

Each fact has exactly one owner: the DispatchStatus owns scheduling and the staged review, the
Worker record owns the checkpoint/transcript the next turn starts from, the MissionTask owns
lifecycle/epoch/binding, and the MissionAttempt owns physical-attempt evidence (ARCHITECTURE.md,
"Managed-work authority"). This module never reads storage, a clock or a model: it is handed the
records a caller already read and reports every way in which they disagree.

A disagreement is a record-keeping fault, never a licence to pick one record over another. The
``holds`` finding therefore keeps the task's locks and blocks recovery's resume/end paths; no
finding ever converts "the dispatch said final" into "the attempt stopped", because a final
dispatch is scheduling/review evidence and nothing more.

Revoked tasks and fenced attempts are exempt from the "possibly live but unbound" rules: ADR-0044
keeps their old attempts deliberately, and an ``unknown`` execution there is a documented legal
pair that the inspection path already handles.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.mission_control.models import MissionAttempt, MissionTask
from ppma.core.workers.model import WorkerRecord, WorkerStatus
from ppma_contracts.dispatches import DispatchStatus

__all__ = ["Inconsistency", "diagnose", "may_still_run"]

_RUNNING: Final[frozenset[ExecutionCondition]] = frozenset(
    {
        ExecutionCondition.STARTING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.WAITING,
    }
)
"""Conditions that name a process the records have not seen stop; ``unknown`` is not one."""

_LIVE: Final[frozenset[ExecutionCondition]] = _RUNNING | {ExecutionCondition.UNKNOWN}

_FINAL: Final[frozenset[DispatchStatus]] = frozenset(
    {DispatchStatus.COMPLETED, DispatchStatus.FAILED, DispatchStatus.CANCELLED}
)

_WITHHOLDS_START: Final[frozenset[str]] = frozenset(
    {"attempt_task_missing", "dispatch_missing_attempt_live"}
)
"""Codes that keep no lock of their own but still name a task no owed start may reach."""


@dataclass(frozen=True)
class Inconsistency:
    """One disagreement between linked records, with the recovery action it demands."""

    task_id: str
    """The task whose records disagree (the check is grouped by task)."""
    code: str
    """Stable machine-readable kind: ``binding_attempt_missing``, ``binding_mismatch``,
    ``live_execution_unbound``, ``attempt_not_bound``, ``attempt_task_missing``,
    ``dispatch_final_attempt_live``, ``dispatch_missing_attempt_live`` or ``stale_worker``."""
    reason: str
    """An actionable sentence naming the task, the records and what to inspect."""
    holds: bool
    """Whether the disagreement may hide a live attempt: recovery keeps the task's locks and
    refuses to resume, end or settle it from the disagreement's own records."""
    dispatch_id: str | None = None
    """The dispatch the disagreement is about, when it names one: a start whose dispatch record is
    missing is the absence a still-owed intent explains (#2226 F7)."""

    @property
    def withholds_start(self) -> bool:
        """Whether recovery also withholds an owed START/RESUME that names this task.

        Every disagreement that could hide a live attempt does: a holding one, an attempt whose
        task record is missing, and a live attempt whose dispatch record cannot be read. None may be
        started by a re-delivery, even where the finding keeps no lock of its own — there is no task
        record to keep one for, or the live attempt already does (#2226 F2, F5, F7). Recovery
        exempts the one absence that is expected rather than a disagreement: a dispatch record the
        task's own undelivered intent has not created yet (``_withheld_starts``).
        """
        return self.holds or self.code in _WITHHOLDS_START


def diagnose(
    *,
    tasks: Mapping[str, MissionTask],
    attempts: Mapping[str, MissionAttempt],
    dispatches: Mapping[str, DispatchStatus | None] | None = None,
    workers: Mapping[str, WorkerRecord] | None = None,
    dispatch_tasks: Mapping[str, str] | None = None,
) -> tuple[Inconsistency, ...]:
    """Every disagreement among the linked records handed in, in a deterministic order.

    ``dispatches`` maps a dispatch id to its status, or to ``None`` when the record an attempt
    names could not be read; an id absent from the mapping means the caller supplied no evidence
    for it, and is not reported. ``workers`` is keyed by Worker key and is matched through
    ``MissionTask.worker_key``; a Worker whose ``running`` dispatch names no mission attempt and
    no mission task is left to the legacy review path. ``dispatch_tasks`` maps a dispatch id to the
    task its own record names, so a Worker's review is found even when no attempt the caller read
    still names that dispatch (#2226 F14).

    ``tasks`` is the complete set of readable task records a caller read: an attempt whose task is
    absent from it (its record missing or unreadable) is reported, never dropped (#2226 F3).
    """
    dispatch_status = dispatches or {}
    live_workers = workers or {}
    by_task: dict[str, list[MissionAttempt]] = defaultdict(list)
    by_dispatch: dict[str, list[MissionAttempt]] = defaultdict(list)
    for attempt in sorted(attempts.values(), key=lambda item: item.attempt_id):
        by_task[attempt.task_id].append(attempt)
        by_dispatch[attempt.dispatch_id].append(attempt)

    found: list[Inconsistency] = []
    for task in sorted(tasks.values(), key=lambda item: item.task_id):
        bound = attempts.get(task.binding.attempt_id) if task.binding is not None else None
        _check_binding(task, bound, found)
        if task.binding is None and _live_task(task):
            found.append(
                Inconsistency(
                    task_id=task.task_id,
                    code="live_execution_unbound",
                    reason=(
                        f"task {task.task_id}: execution is {task.execution.value} but no current "
                        "binding names the attempt; keep the task's locks and inspect the "
                        "execution before resuming"
                    ),
                    holds=True,
                )
            )
        for attempt in by_task.get(task.task_id, ()):
            _check_attempt(task, attempt, dispatch_status, found)

    for task_id in sorted(set(by_task) - set(tasks)):
        for attempt in by_task[task_id]:
            _check_orphan(attempt, found)

    if live_workers:
        _check_workers(
            tasks,
            by_dispatch,
            by_task,
            dispatch_status,
            live_workers,
            found,
            dispatch_tasks or {},
        )

    return tuple(sorted(found, key=lambda item: (item.task_id, item.code, item.reason)))


def may_still_run(task: MissionTask | None, attempts: Iterable[MissionAttempt] = ()) -> bool:
    """Whether anything handed in still allows a running process for one managed task.

    The one predicate recovery and the check share, so a Worker review and a consistency finding
    cannot disagree about liveness (#2226 F1). ``None`` for ``task`` means its record is missing
    or unreadable, and absence is not evidence of a stop — nor is a binding whose attempt record
    was not handed in. A revoked task keeps the documented §11 exemption only while nothing says a
    process runs: revocation ends authorization, not execution, so a start/running/waiting
    execution or attempt still keeps the task's locks and the Worker's review (#2226 F4). The
    binding is read before that exemption too, whether it names a running condition or an attempt
    record that was not handed in (#2226 F6). A fenced attempt is retained evidence of an older
    epoch (ADR-0044), not a process that may still run. The attempts are read once up front, so a
    one-shot iterable answers exactly as a list does (#2226 F9).
    """
    if task is None:
        return True
    read = tuple(attempts)
    live = [attempt for attempt in read if attempt.live and not attempt.fenced]
    if task.execution in _RUNNING or any(attempt.condition in _RUNNING for attempt in live):
        return True
    if task.binding is not None and not any(
        attempt.attempt_id == task.binding.attempt_id for attempt in read
    ):
        # The bound attempt's record was not handed in: absence is not a stop (#2226 F1, F6), and
        # revocation does not make it one — a revoked task whose evidence is unreadable cannot be
        # exempted from inspection.
        return True
    if task.lifecycle is TaskLifecycle.REVOKED:
        # Revoked with an unconfirmed stop is the documented legal pair (§11). The task row may say
        # ``unknown``/``stopped``, but a binding that still names a running condition is recorded
        # evidence of a process, so only binding evidence is left to consult (#2226 F4, F6).
        return task.binding is not None and task.binding.status in _RUNNING
    if task.execution in _LIVE or (task.binding is not None and task.binding.status in _LIVE):
        return True
    return bool(live)


def _live_task(task: MissionTask) -> bool:
    """Whether the task's own execution column may still name a running process."""
    if task.lifecycle is TaskLifecycle.REVOKED:
        # Revoked with an unconfirmed stop is a legal pair (§11); nothing is left to resume.
        return False
    return task.execution in _LIVE


def _check_binding(
    task: MissionTask, bound: MissionAttempt | None, found: list[Inconsistency]
) -> None:
    """The binding names exactly one attempt, and both agree with the task's execution."""
    binding = task.binding
    if binding is None:
        return
    if bound is None:
        found.append(
            Inconsistency(
                task_id=task.task_id,
                code="binding_attempt_missing",
                reason=(
                    f"task {task.task_id}: binding names attempt {binding.attempt_id} but no "
                    "attempt record was read; keep the task's locks and inspect the execution "
                    "before resuming"
                ),
                holds=True,
            )
        )
        return
    disagreements: list[str] = []
    if bound.task_id != task.task_id:
        disagreements.append(f"attempt {bound.attempt_id} belongs to task {bound.task_id}")
    if bound.dispatch_id != binding.dispatch_id:
        disagreements.append(
            f"binding names dispatch {binding.dispatch_id}, "
            f"attempt names dispatch {bound.dispatch_id}"
        )
    if bound.condition is not binding.status:
        disagreements.append(
            f"binding status {binding.status.value} vs attempt condition {bound.condition.value}"
        )
    if binding.status is not task.execution:
        disagreements.append(
            f"binding status {binding.status.value} vs task execution {task.execution.value}"
        )
    if disagreements:
        found.append(
            Inconsistency(
                task_id=task.task_id,
                code="binding_mismatch",
                reason=(
                    f"task {task.task_id}: binding and attempt record disagree "
                    f"({'; '.join(disagreements)}); keep the task's locks and inspect the "
                    "execution before resuming"
                ),
                holds=True,
            )
        )


def _check_attempt(
    task: MissionTask,
    attempt: MissionAttempt,
    dispatches: Mapping[str, DispatchStatus | None],
    found: list[Inconsistency],
) -> None:
    """A possibly live attempt needs a binding, and a dispatch status that does not deny it."""
    if not attempt.live:
        return
    retained = attempt.fenced or task.lifecycle is TaskLifecycle.REVOKED
    bound = task.binding is not None and task.binding.attempt_id == attempt.attempt_id
    if not bound and not retained:
        found.append(
            Inconsistency(
                task_id=task.task_id,
                code="attempt_not_bound",
                reason=(
                    f"task {task.task_id}: attempt {attempt.attempt_id} may still be live but is "
                    "not the current binding; keep the task's locks and inspect the execution "
                    "before resuming"
                ),
                holds=True,
            )
        )
    # §11's exemption covers the binding rule, never a dispatch record that denies the liveness:
    # a revoked task's own attempt may still be running, and a final dispatch beside it is exactly
    # the disagreement this check reports. Only a fenced attempt is retained evidence of an older
    # epoch whose dispatch may legitimately have closed (ADR-0044, #2226 F13).
    if attempt.fenced or attempt.dispatch_id not in dispatches:
        return
    status = dispatches[attempt.dispatch_id]
    if status is None:
        # A missing dispatch record proves nothing either way, but it does not add a hold: the
        # attempt itself already says it may be live, so every rule that keeps its locks has
        # fired. Report it so the record set can be repaired, without duplicating that hold.
        found.append(
            Inconsistency(
                task_id=task.task_id,
                code="dispatch_missing_attempt_live",
                reason=(
                    f"task {task.task_id}: attempt {attempt.attempt_id} may still be live but its "
                    f"dispatch {attempt.dispatch_id} cannot be read; inspect the execution before "
                    "releasing its locks"
                ),
                holds=False,
                dispatch_id=attempt.dispatch_id,
            )
        )
    elif status in _FINAL:
        found.append(
            Inconsistency(
                task_id=task.task_id,
                code="dispatch_final_attempt_live",
                reason=(
                    f"task {task.task_id}: dispatch {attempt.dispatch_id} is {status.value} while "
                    f"attempt {attempt.attempt_id} may still be live; a final dispatch is not a "
                    "stop, inspect the execution before ending the task"
                ),
                holds=True,
            )
        )


def _check_orphan(attempt: MissionAttempt, found: list[Inconsistency]) -> None:
    """An attempt whose task record is missing or unreadable is a fault worth naming (#2226 F3)."""
    state = "may still be live" if attempt.live else "has ended"
    found.append(
        Inconsistency(
            task_id=attempt.task_id,
            code="attempt_task_missing",
            reason=(
                f"task {attempt.task_id}: attempt {attempt.attempt_id} {state} but no readable "
                "task record was read; inspect the execution and repair the task record"
            ),
            # A live orphan may hide a running process, but there is no task record to keep a
            # lock for: the missing record already holds everything that names the task, and this
            # finding is the diagnostic naming the attempt to inspect (#2226 F3).
            holds=False,
        )
    )


def _check_workers(
    tasks: Mapping[str, MissionTask],
    by_dispatch: Mapping[str, list[MissionAttempt]],
    by_task: Mapping[str, list[MissionAttempt]],
    dispatches: Mapping[str, DispatchStatus | None],
    workers: Mapping[str, WorkerRecord],
    found: list[Inconsistency],
    dispatch_tasks: Mapping[str, str],
) -> None:
    """A Worker still ``running`` a dispatch its mission already closed has a review owed.

    The finding answers the question the settlement path asks — ``may_still_run`` over everything
    the task records, not only the attempts naming the Worker's dispatch — so a Worker recovery
    will not settle is never reported as one whose review is merely owed (#2226 F10). An attempt
    whose task record is missing or unreadable still names the Worker's review: the finding is the
    only place that says which attempt to inspect (#2226 F3). A dispatch whose own record names its
    mission task names the review even when every attempt on it is gone: the Worker is still
    holding a dispatch the mission already closed, and that is the fact the review is about
    (#2226 F14).
    """
    for worker in sorted(workers.values(), key=lambda item: item.key):
        if worker.status is WorkerStatus.IDLE or worker.running is None:
            continue
        if worker.running not in dispatches:
            continue
        status = dispatches[worker.running]
        if status is not None and status not in _FINAL:
            continue
        closing = "missing" if status is None else status.value
        related: dict[str, list[MissionAttempt]] = defaultdict(list)
        for attempt in by_dispatch.get(worker.running, ()):
            related[attempt.task_id].append(attempt)
        named = dispatch_tasks.get(worker.running)
        if named is not None:
            related.setdefault(named, [])
        for task_id in sorted(related):
            task = tasks.get(task_id)
            every = by_task.get(task_id, related[task_id])
            live = [attempt for attempt in every if _attempt_may_run(task, attempt)]
            still = may_still_run(task, every)
            if live:
                consequence = (
                    f"attempt {live[0].attempt_id} may still be live; inspect the attempt before "
                    "settling the Worker"
                )
            elif still:
                consequence = (
                    f"{_still_running_evidence(task, every)}; inspect the execution before "
                    "settling the Worker"
                )
            else:
                consequence = "every recorded attempt already ended; its review is owed"
            found.append(
                Inconsistency(
                    task_id=task_id,
                    code="stale_worker",
                    reason=(
                        f"task {task_id}: worker {worker.key} is still running dispatch "
                        f"{worker.running}, which is {closing}; {consequence}"
                    ),
                    holds=still and task is not None,
                )
            )


def _still_running_evidence(task: MissionTask | None, every: Sequence[MissionAttempt]) -> str:
    """The record that still allows a running process for a task whose attempts all ended."""
    if task is None:
        return "its task record cannot be read"
    if task.lifecycle is not TaskLifecycle.REVOKED and task.execution in _LIVE:
        return f"the task's execution is {task.execution.value}"
    if task.binding is not None and not any(
        attempt.attempt_id == task.binding.attempt_id for attempt in every
    ):
        return (
            f"the task's binding names attempt {task.binding.attempt_id}, whose record was not read"
        )
    if task.binding is not None:
        return (
            f"the task's binding says {task.binding.status.value} while its execution is "
            f"{task.execution.value}"
        )
    return f"the task's execution is {task.execution.value}"


def _attempt_may_run(task: MissionTask | None, attempt: MissionAttempt) -> bool:
    """Whether one attempt may still be a running process for its (possibly absent) task.

    A revoked task's attempt is evidence only while it names a start/running/waiting condition;
    its retained ``unknown`` end is the §11 exemption, not a process to wait for (#2226 F4).
    """
    if not attempt.live or attempt.fenced:
        return False
    if task is None or task.lifecycle is not TaskLifecycle.REVOKED:
        return True
    return attempt.condition in _RUNNING
