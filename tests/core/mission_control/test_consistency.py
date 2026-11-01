"""Cross-record consistency checks for managed mission records (#1518).

A DispatchStatus says how dispatch scheduling and the staged review went; a Worker record says
what checkpoint/transcript the next turn starts from; a MissionTask owns lifecycle, epoch and the
current binding; a MissionAttempt is the physical-attempt evidence. Each fact has one owner, so a
disagreement is a record-keeping fault, not a fact one record can overwrite with another. These
tests pin the model-free check: it reports every disagreement, never converts "the dispatch said
final" into "the attempt stopped", and marks the findings that must keep locks and block recovery.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ppma.common.mission_protocol import (
    ExecutionBinding,
    ExecutionCondition,
    TaskLifecycle,
)
from ppma.core.mission_control.consistency import Inconsistency, diagnose, may_still_run
from ppma.core.mission_control.models import MissionAttempt, MissionTask
from ppma.core.workers.model import Partition, WorkerRecord, WorkerStatus
from ppma_contracts.dispatches import DispatchStatus

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
SPACE = "me"
TASK = "task-1"
WORKER = "worker-1"
ATTEMPT = "01JB" + "0" * 20 + "02"
ATTEMPT_2 = "01JB" + "0" * 20 + "05"
DISPATCH = "01JB" + "0" * 20 + "03"
OTHER_DISPATCH = "01JB" + "0" * 20 + "04"


def _task(
    *,
    lifecycle: TaskLifecycle = TaskLifecycle.RUNNING,
    execution: ExecutionCondition = ExecutionCondition.RUNNING,
    binding: ExecutionBinding | object | None = ...,
    task_id: str = TASK,
) -> MissionTask:
    """One managed task; ``binding`` defaults to a binding for ``ATTEMPT``/``DISPATCH``."""
    if binding is ...:
        binding = _binding()
    return MissionTask(
        task_id=task_id,
        space=SPACE,
        work_key=WORKER,
        worker_key=WORKER,
        partition="calendar/primary",
        task_revision=1,
        owner_epoch=1,
        lifecycle=lifecycle,
        execution=execution,
        binding=binding,
        created_at=NOW,
        updated_at=NOW,
        managed=True,
    )


def _binding(
    *,
    attempt_id: str = ATTEMPT,
    dispatch_id: str = DISPATCH,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
) -> ExecutionBinding:
    return ExecutionBinding(
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        status=status,
        status_sequence=1,
        start_revision=1,
    )


def _attempt(
    *,
    attempt_id: str = ATTEMPT,
    task_id: str = TASK,
    dispatch_id: str = DISPATCH,
    condition: ExecutionCondition = ExecutionCondition.RUNNING,
    fenced: bool = False,
) -> MissionAttempt:
    return MissionAttempt(
        attempt_id=attempt_id,
        task_id=task_id,
        dispatch_id=dispatch_id,
        owner_epoch=1,
        condition=condition,
        status_sequence=1,
        start_revision=1,
        fenced=fenced,
        created_at=NOW,
    )


def _worker(
    *, key: str = WORKER, running: str = DISPATCH, status: WorkerStatus = WorkerStatus.RUNNING
) -> WorkerRecord:
    return WorkerRecord(
        key=key,
        partition=Partition(space=SPACE, engine="codex"),
        status=status,
        running=running,
        watermark=1,
        created_at=NOW,
        last_input_at=NOW,
    )


def _codes(findings: tuple[Inconsistency, ...]) -> tuple[str, ...]:
    return tuple(finding.code for finding in findings)


def test_linked_records_that_agree_produce_no_finding() -> None:
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: DispatchStatus.RUNNING},
        workers={WORKER: _worker()},
    )
    assert findings == ()


def test_a_binding_whose_attempt_is_missing_is_reported_and_holds() -> None:
    findings = diagnose(tasks={TASK: _task()}, attempts={})
    assert _codes(findings) == ("binding_attempt_missing",)
    assert findings[0].task_id == TASK
    assert findings[0].holds is True
    assert ATTEMPT in findings[0].reason


def test_a_binding_that_disagrees_with_its_attempt_is_reported_and_holds() -> None:
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={ATTEMPT: _attempt(dispatch_id=OTHER_DISPATCH)},
    )
    assert _codes(findings) == ("binding_mismatch",)
    assert findings[0].holds is True
    assert "dispatch" in findings[0].reason


def test_a_binding_status_that_disagrees_with_the_task_execution_is_reported() -> None:
    findings = diagnose(
        tasks={TASK: _task(execution=ExecutionCondition.RUNNING)},
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.STOPPED)},
        dispatches={DISPATCH: DispatchStatus.CANCELLED},
    )
    assert _codes(findings) == ("binding_mismatch",)
    assert findings[0].holds is True


def test_a_possibly_live_execution_without_a_binding_is_reported_and_holds() -> None:
    findings = diagnose(
        tasks={TASK: _task(execution=ExecutionCondition.UNKNOWN, binding=None)}, attempts={}
    )
    assert _codes(findings) == ("live_execution_unbound",)
    assert findings[0].holds is True


def test_a_binding_without_a_live_attempt_is_not_itself_a_disagreement() -> None:
    """A confirmed stop keeps the binding; ``stopped`` in both places is not a mismatch."""
    findings = diagnose(
        tasks={
            TASK: _task(
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding(status=ExecutionCondition.STOPPED),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.STOPPED)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
    )
    assert findings == ()


def test_a_possibly_live_attempt_named_by_no_binding_is_reported_and_holds() -> None:
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={
            ATTEMPT: _attempt(),
            ATTEMPT_2: _attempt(attempt_id=ATTEMPT_2, condition=ExecutionCondition.UNKNOWN),
        },
    )
    assert _codes(findings) == ("attempt_not_bound",)
    assert findings[0].task_id == TASK
    assert findings[0].holds is True
    assert ATTEMPT_2 in findings[0].reason


def test_the_retained_fenced_attempt_of_a_revoked_task_is_not_a_disagreement() -> None:
    findings = diagnose(
        tasks={
            TASK: _task(
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(status=ExecutionCondition.UNKNOWN),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.UNKNOWN, fenced=True)},
        dispatches={DISPATCH: DispatchStatus.CANCELLED},
    )
    assert findings == ()


def test_a_final_dispatch_beside_a_revoked_tasks_live_attempt_is_reported() -> None:
    """#2226 F13: §11 exempts the binding rule, not a dispatch record that denies the liveness."""
    findings = diagnose(
        tasks={
            TASK: _task(
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.RUNNING,
                binding=_binding(),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.RUNNING)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
    )

    assert _codes(findings) == ("dispatch_final_attempt_live",)
    assert findings[0].holds is True


def test_a_stale_worker_whose_dispatch_names_its_task_is_reported() -> None:
    """#2226 F14: the dispatch's own task id links a Worker whose attempts are gone."""
    findings = diagnose(
        tasks={
            TASK: _task(
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(
                    attempt_id=ATTEMPT_2,
                    dispatch_id=OTHER_DISPATCH,
                    status=ExecutionCondition.UNKNOWN,
                ),
            )
        },
        attempts={
            ATTEMPT_2: _attempt(
                attempt_id=ATTEMPT_2,
                dispatch_id=OTHER_DISPATCH,
                condition=ExecutionCondition.UNKNOWN,
            )
        },
        dispatches={DISPATCH: DispatchStatus.COMPLETED, OTHER_DISPATCH: DispatchStatus.RUNNING},
        workers={WORKER: _worker()},
        dispatch_tasks={DISPATCH: TASK},
    )

    stale = [finding for finding in findings if finding.code == "stale_worker"]
    assert len(stale) == 1, "the dispatch's task id names the review the Worker is owed"
    assert stale[0].holds is True, "recovery keeps this Worker, so the finding must say so"


def test_a_final_dispatch_with_a_possibly_live_attempt_is_reported_never_read_as_stopped() -> None:
    findings = diagnose(
        tasks={
            TASK: _task(
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(status=ExecutionCondition.UNKNOWN),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.UNKNOWN)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
    )
    assert _codes(findings) == ("dispatch_final_attempt_live",)
    assert findings[0].holds is True
    assert "not a stop" in findings[0].reason


def test_a_missing_dispatch_record_for_a_live_attempt_is_reported_without_its_own_hold() -> None:
    """The attempt's own liveness already holds the task; a missing dispatch adds no second hold."""
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: None},
    )
    assert _codes(findings) == ("dispatch_missing_attempt_live",)
    assert findings[0].holds is False
    assert "cannot be read" in findings[0].reason


def test_a_worker_still_running_its_final_dispatch_is_reported_and_holds() -> None:
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: DispatchStatus.FAILED},
        workers={WORKER: _worker()},
    )
    assert _codes(findings) == ("dispatch_final_attempt_live", "stale_worker")
    stale = next(finding for finding in findings if finding.code == "stale_worker")
    assert stale.task_id == TASK
    assert stale.holds is True
    assert "worker-1" in stale.reason
    assert DISPATCH in stale.reason


def test_a_worker_still_running_a_settled_dispatch_is_reported_but_does_not_hold() -> None:
    """The review is owed; the attempt ended, so this alone must not block a task's recovery."""
    findings = diagnose(
        tasks={
            TASK: _task(
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding(status=ExecutionCondition.STOPPED),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.STOPPED)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
        workers={WORKER: _worker()},
    )
    assert _codes(findings) == ("stale_worker",)
    assert findings[0].holds is False


def test_a_worker_running_a_dispatch_the_mission_records_do_not_name_is_not_reported() -> None:
    """Without mission-attempt evidence the legacy Worker review path stays in charge."""
    findings = diagnose(
        tasks={TASK: _task()},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: DispatchStatus.RUNNING},
        workers={WORKER: _worker(running=OTHER_DISPATCH)},
    )
    assert findings == ()


def test_a_live_attempt_whose_task_record_is_missing_is_reported() -> None:
    """A task record lost under a surviving attempt is a diagnostic, not silence (#2226 F3)."""
    findings = diagnose(
        tasks={},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: DispatchStatus.RUNNING},
    )

    assert _codes(findings) == ("attempt_task_missing",)
    assert findings[0].task_id == TASK
    assert ATTEMPT in findings[0].reason
    assert findings[0].holds is False, "the missing task record already holds what names it"


def test_a_settled_attempt_whose_task_record_is_missing_is_reported_without_a_hold() -> None:
    """The record fault is still reported; an ended attempt hides no running process."""
    findings = diagnose(
        tasks={},
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.STOPPED)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
    )

    assert _codes(findings) == ("attempt_task_missing",)
    assert findings[0].holds is False


def test_a_worker_closed_dispatch_with_an_orphan_live_attempt_names_the_attempt() -> None:
    """Without a task record the Worker is still reported, with the attempt to inspect."""
    findings = diagnose(
        tasks={},
        attempts={ATTEMPT: _attempt()},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
        workers={WORKER: _worker()},
    )

    stale = [finding for finding in findings if finding.code == "stale_worker"]
    assert len(stale) == 1
    assert ATTEMPT in stale[0].reason
    assert stale[0].holds is False, "no task record is left to keep a lock for"


def test_a_revoked_task_whose_execution_may_still_run_holds_its_worker_review() -> None:
    """#2226 F4: revocation ends authorization, not execution; the review waits for the stop."""
    findings = diagnose(
        tasks={
            TASK: _task(
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.RUNNING,
                binding=_binding(),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.RUNNING)},
        dispatches={DISPATCH: DispatchStatus.COMPLETED},
        workers={WORKER: _worker()},
    )

    stale = [finding for finding in findings if finding.code == "stale_worker"]
    assert len(stale) == 1
    assert "may still be live" in stale[0].reason
    assert stale[0].holds is True


def test_may_still_run_keeps_a_revoked_task_whose_execution_has_not_stopped() -> None:
    revoked = _task(lifecycle=TaskLifecycle.REVOKED, execution=ExecutionCondition.RUNNING)

    assert may_still_run(revoked) is True
    assert (
        may_still_run(
            _task(
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(status=ExecutionCondition.UNKNOWN),
            ),
            [_attempt(condition=ExecutionCondition.UNKNOWN)],
        )
        is False
    ), "§11: revoked with an unconfirmed stop is the documented legal pair"
    assert (
        may_still_run(
            _task(
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding(status=ExecutionCondition.STOPPED),
            ),
            [_attempt(condition=ExecutionCondition.STOPPED)],
        )
        is False
    )


def test_may_still_run_does_not_read_a_missing_bound_attempt_as_a_stop() -> None:
    """#2226 F1: the binding names an attempt whose record is gone; absence proves nothing."""
    settled = _task(
        lifecycle=TaskLifecycle.PAUSED,
        execution=ExecutionCondition.STOPPED,
        binding=_binding(status=ExecutionCondition.STOPPED),
    )

    assert may_still_run(settled) is True


def test_may_still_run_keeps_a_revoked_task_whose_binding_names_a_missing_attempt() -> None:
    """#2226 F6: revocation does not turn the F1 evidence — an unreadable attempt — into a stop."""
    revoked = _task(
        lifecycle=TaskLifecycle.REVOKED,
        execution=ExecutionCondition.UNKNOWN,
        binding=_binding(status=ExecutionCondition.UNKNOWN),
    )

    assert may_still_run(revoked) is True


def test_may_still_run_keeps_a_revoked_task_whose_binding_says_running() -> None:
    """#2226 F6: the binding is liveness evidence even when the task row says ``unknown``."""
    revoked = _task(
        lifecycle=TaskLifecycle.REVOKED,
        execution=ExecutionCondition.UNKNOWN,
        binding=_binding(status=ExecutionCondition.RUNNING),
    )

    assert may_still_run(revoked, [_attempt(condition=ExecutionCondition.UNKNOWN)]) is True


def test_a_live_attempt_whose_dispatch_record_is_missing_withholds_its_start() -> None:
    """#2226 F7: a record set that disagrees does not re-deliver an owed START either.

    The finding keeps no lock — the live attempt already does — but the start it would hand over
    names a task whose physical stop is unproven, which is what F5 established for orphans.
    """
    findings = diagnose(
        tasks={
            TASK: _task(
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(status=ExecutionCondition.UNKNOWN),
            )
        },
        attempts={ATTEMPT: _attempt(condition=ExecutionCondition.UNKNOWN)},
        dispatches={DISPATCH: None},
    )

    assert _codes(findings) == ("dispatch_missing_attempt_live",)
    assert findings[0].holds is False, "the live attempt already keeps the task's locks"
    assert findings[0].withholds_start is True


def test_may_still_run_reads_a_one_shot_iterator_once() -> None:
    """#2226 F9: a generator is consumed by the first pass, not read as "no attempt recorded"."""
    settled = _task(
        lifecycle=TaskLifecycle.PAUSED,
        execution=ExecutionCondition.STOPPED,
        binding=_binding(status=ExecutionCondition.STOPPED),
    )
    attempts = iter([_attempt(condition=ExecutionCondition.STOPPED)])

    assert may_still_run(settled, attempts) is False


def test_a_stale_worker_finding_agrees_with_the_settlement_path() -> None:
    """#2226 F10: the finding keeps the Worker while anything the task records may still run."""
    findings = diagnose(
        tasks={
            TASK: _task(
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(
                    attempt_id=ATTEMPT_2,
                    dispatch_id=OTHER_DISPATCH,
                    status=ExecutionCondition.UNKNOWN,
                ),
            )
        },
        attempts={
            ATTEMPT: _attempt(condition=ExecutionCondition.STOPPED),
            ATTEMPT_2: _attempt(
                attempt_id=ATTEMPT_2,
                dispatch_id=OTHER_DISPATCH,
                condition=ExecutionCondition.UNKNOWN,
            ),
        },
        dispatches={DISPATCH: DispatchStatus.COMPLETED, OTHER_DISPATCH: DispatchStatus.RUNNING},
        workers={WORKER: _worker()},
    )

    stale = [finding for finding in findings if finding.code == "stale_worker"]
    assert len(stale) == 1
    assert "every recorded attempt already ended" not in stale[0].reason
    assert ATTEMPT_2 in stale[0].reason, "the reason names the attempt that may still be live"
    assert stale[0].holds is True, "recovery keeps this Worker, so the finding must say so"


def test_the_same_records_always_produce_the_same_findings() -> None:
    tasks = {TASK: _task()}
    attempts = {
        ATTEMPT: _attempt(),
        ATTEMPT_2: _attempt(attempt_id=ATTEMPT_2, condition=ExecutionCondition.UNKNOWN),
    }
    first = diagnose(tasks=tasks, attempts=attempts)
    second = diagnose(tasks=tasks, attempts=dict(reversed(list(attempts.items()))))
    assert first == second
