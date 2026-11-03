"""Pure mission-task lifecycle transitions (handoff doc §13.1, §13.2, §17).

One place decides what an authorized control or an execution report does to the pair
``(lifecycle, execution condition)``. ``TaskLifecycle`` and ``ExecutionCondition`` stay separate
columns: ``revoked``/``completed`` with ``unknown`` execution is a legal pair, and a timeout is
never a pause. Nothing here reads a clock, touches storage or mutates its input: the caller
commits whatever :class:`LifecycleStep` reports.

The step's flags describe the effects a caller may commit. They are set exactly where the handoff
document names them: a verified stop releases the dead execution's locks, a revoke or an accepted
terminal disposition retires the task's routes and disposes unconsumed input, and a step that
changes nothing carries no effects at all. Locks are never released on an unconfirmed stop
(#1519): a terminal lifecycle whose execution is ``unknown`` keeps its lock record until a result
proves the stop. A refused step carries the input pair unchanged and every flag cleared, so a
caller can never read a refusal as progress.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.mission_control.locks import execution_ended, release_allowed

__all__ = [
    "LifecycleAction",
    "LifecycleStep",
    "next_step",
    "possibly_live",
    "startable",
    "terminal",
]

_TERMINAL: frozenset[TaskLifecycle] = frozenset(
    {TaskLifecycle.REVOKED, TaskLifecycle.COMPLETED, TaskLifecycle.FAILED}
)
"""Terminal lifecycles: nothing after them moves the task again."""

_OBSERVABLE: frozenset[TaskLifecycle] = frozenset(
    {TaskLifecycle.RUNNING, TaskLifecycle.WAITING, TaskLifecycle.PAUSING}
)
"""Where a running/waiting report is meaningful; ``pausing`` observes without being cancelled."""


class LifecycleAction(StrEnum):
    """The actions that drive a mission task lifecycle transition."""

    START = "start"
    RUNNING = "running"
    WAITING = "waiting"
    PAUSE = "pause"
    STOP_CONFIRMED = "stop_confirmed"
    STOP_UNCONFIRMED = "stop_unconfirmed"
    RESUME = "resume"
    REVOKE = "revoke"
    EXECUTION_COMPLETED = "execution_completed"
    DELIVERABLE_ACCEPTED = "deliverable_accepted"
    FAILURE_ACCEPTED = "failure_accepted"


@dataclass(frozen=True, slots=True)
class LifecycleStep:
    """The outcome of one action on one lifecycle/execution pair, as a pure record."""

    accepted: bool
    changed: bool
    lifecycle: TaskLifecycle
    execution: ExecutionCondition | None
    reason: str
    accept_new_input: bool
    retain_pending: bool
    release_locks: bool
    retire_routes: bool


def _is_terminal(lifecycle: TaskLifecycle) -> bool:
    """Whether no further action may move this task."""
    return lifecycle in _TERMINAL


def terminal(lifecycle: TaskLifecycle) -> bool:
    """Whether the authority has settled this lifecycle (§13.1, #1519).

    A caller that would otherwise re-declare the terminal set asks this instead, so one table
    decides when a pair may still move.
    """
    return _is_terminal(lifecycle)


def possibly_live(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> bool:
    """Whether an execution may still be running for this pair (§13.2).

    ``unknown`` counts as possibly live, so an unconfirmed stop blocks a fresh start; an ended
    execution — a stop or a failure — a terminal lifecycle, or a ``ready`` task that never started
    does not.
    """
    if execution_ended(execution):
        return False
    if _is_terminal(lifecycle):
        return False
    return not (lifecycle is TaskLifecycle.READY and execution is None)


def startable(lifecycle: TaskLifecycle, *, binding_live: bool) -> bool:
    """Whether an authorized start/resume is lawful here at all (§13.1).

    A live published binding already owns the task, so a second start would race it.
    """
    if binding_live:
        return False
    return lifecycle in (TaskLifecycle.READY, TaskLifecycle.PAUSED)


def _step(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    reason: str,
    *,
    changed: bool,
    accept_new_input: bool = False,
    retain_pending: bool = False,
    release_locks: bool = False,
    retire_routes: bool = False,
) -> LifecycleStep:
    """An accepted step. Flags default to "no effect" so an unchanged step carries none."""
    return LifecycleStep(
        accepted=True,
        changed=changed,
        lifecycle=lifecycle,
        execution=execution,
        reason=reason,
        accept_new_input=accept_new_input,
        retain_pending=retain_pending,
        release_locks=release_locks,
        retire_routes=retire_routes,
    )


def _refused(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None, reason: str
) -> LifecycleStep:
    """A lawful refusal: the input pair is echoed back untouched and every flag is clear."""
    return LifecycleStep(
        accepted=False,
        changed=False,
        lifecycle=lifecycle,
        execution=execution,
        reason=reason,
        accept_new_input=False,
        retain_pending=False,
        release_locks=False,
        retire_routes=False,
    )


def _start(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> LifecycleStep:
    """An authorized start/resume begins execution (§13.1, L01)."""
    if lifecycle not in (TaskLifecycle.READY, TaskLifecycle.PAUSED):
        return _refused(lifecycle, execution, "start requires ready or paused")
    if possibly_live(lifecycle, execution):
        # Includes paused with ``None``/``unknown`` execution: inspect before starting again.
        return _refused(lifecycle, execution, "execution not confirmed stopped")
    return _step(
        TaskLifecycle.RUNNING,
        ExecutionCondition.STARTING,
        "start accepted",
        changed=True,
        retain_pending=True,
    )


def _observe(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    action: LifecycleAction,
) -> LifecycleStep:
    """A running/waiting report from the current execution (L02)."""
    if lifecycle not in _OBSERVABLE:
        return _refused(lifecycle, execution, f"{action.value} not observable here")
    observed = ExecutionCondition(action.value)
    if lifecycle is TaskLifecycle.PAUSING:
        # An observation never resurrects a running task nor cancels a committed pause.
        return _step(
            TaskLifecycle.PAUSING,
            observed,
            f"{action.value} observed while pausing",
            changed=execution is not observed,
            retain_pending=True,
        )
    return _step(
        TaskLifecycle(observed.value),
        observed,
        f"{action.value} observed",
        changed=True,
        accept_new_input=True,
        retain_pending=True,
    )


def _pause(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> LifecycleStep:
    """An authorized pause: only a verified stop may reach ``paused`` (L03)."""
    if _is_terminal(lifecycle):
        return _refused(lifecycle, execution, "pause on terminal task")
    if lifecycle in (TaskLifecycle.PAUSING, TaskLifecycle.PAUSED):
        return _step(lifecycle, execution, "already pausing or paused", changed=False)
    if lifecycle is TaskLifecycle.READY and execution is None:
        # Nothing was ever started, so there is nothing to stop.
        return _step(
            TaskLifecycle.PAUSED,
            None,
            "pause of a task that never started",
            changed=True,
            retain_pending=True,
        )
    if execution_ended(execution):
        # Already confirmed dead: no need to pass through ``pausing``. The end this skips is
        # still a verified end — a failure as much as a stop — so the dead execution's locks go
        # here rather than waiting for a resume or a revoke that may never come, and the
        # condition stays the one the record already carries (#1519).
        return _step(
            TaskLifecycle.PAUSED,
            execution,
            "pause after a proven end",
            changed=True,
            retain_pending=True,
            release_locks=True,
        )
    return _step(
        TaskLifecycle.PAUSING,
        execution,
        "pause committed",
        changed=True,
        retain_pending=True,
    )


def _stop_confirmed(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> LifecycleStep:
    """A verified stop, either as the answer to a pause or as an unexpected death (L03)."""
    if _is_terminal(lifecycle):
        return _refused(lifecycle, execution, "stop on terminal task")
    if lifecycle is TaskLifecycle.PAUSING:
        return _step(
            TaskLifecycle.PAUSED,
            ExecutionCondition.STOPPED,
            "verified stop",
            changed=True,
            retain_pending=True,
            release_locks=True,
        )
    if lifecycle is TaskLifecycle.PAUSED:
        # The execution moved only now, so the locks of that dead execution go with it.
        moved = execution is not ExecutionCondition.STOPPED
        return _step(
            TaskLifecycle.PAUSED,
            ExecutionCondition.STOPPED,
            "verified stop of a paused task",
            changed=moved,
            retain_pending=True,
            release_locks=moved,
        )
    if lifecycle in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
        # No authorized pause asked for this: the execution died on its own.
        return _step(
            TaskLifecycle.FAILED,
            ExecutionCondition.STOPPED,
            "unexpected stop",
            changed=True,
            release_locks=True,
        )
    return _step(
        TaskLifecycle.FAILED,
        ExecutionCondition.STOPPED,
        "stop before start",
        changed=True,
        release_locks=True,
    )


def _stop_unconfirmed(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> LifecycleStep:
    """A stop with no proof: the condition becomes ``unknown``, the lifecycle never moves (L04)."""
    return _step(
        lifecycle,
        ExecutionCondition.UNKNOWN,
        "stop unconfirmed",
        changed=execution is not ExecutionCondition.UNKNOWN,
    )


def _resume(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> LifecycleStep:
    """An authorized resume; from ``paused`` it needs a confirmed stop (L01)."""
    if _is_terminal(lifecycle):
        return _refused(lifecycle, execution, "resume on terminal task")
    if lifecycle is TaskLifecycle.PAUSING:
        return _refused(lifecycle, execution, "resume during pausing")
    if lifecycle is TaskLifecycle.PAUSED:
        if not execution_ended(execution):
            # A pause that kept a proven end — a stop or a failure — is resumable; one whose
            # execution was never proven over is not (#1519 F10).
            return _refused(lifecycle, execution, "pause not confirmed ended")
        return _step(
            TaskLifecycle.RUNNING,
            ExecutionCondition.STARTING,
            "resume accepted",
            changed=True,
            retain_pending=True,
        )
    if lifecycle in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
        return _step(lifecycle, execution, "already running", changed=False)
    return _start(lifecycle, execution)


def _revoke(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> LifecycleStep:
    """Revoke: terminal, disposes unconsumed input, retires routes and releases ended locks (L12).

    An unconfirmed stop becomes ``unknown`` and keeps the locks: the process may still hold the
    resource, and a later proven stop settles it through this same step (#1519).
    """
    if _is_terminal(lifecycle):
        return _step(
            lifecycle,
            execution,
            "already terminal",
            changed=False,
            release_locks=release_allowed(execution),
        )
    settled = execution if execution_ended(execution) else ExecutionCondition.UNKNOWN
    return _step(
        TaskLifecycle.REVOKED,
        settled,
        "revoked",
        changed=True,
        release_locks=release_allowed(settled),
        retire_routes=True,
    )


def _execution_completed(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> LifecycleStep:
    """A finished execution is a report, not an acceptance, so it waits (L13)."""
    if lifecycle in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
        return _step(
            TaskLifecycle.WAITING,
            ExecutionCondition.STOPPED,
            "execution completed, awaiting acceptance",
            # A result that arrives after the pair already reads ``waiting``/``stopped`` — the
            # status path proved the end first — reports nothing new (§13.2, #1519).
            changed=(
                lifecycle is not TaskLifecycle.WAITING
                or execution is not ExecutionCondition.STOPPED
            ),
            retain_pending=True,
            # The step records the execution as ended, so the lock it held may go: waiting for
            # an acceptance nobody may ever send would block the resource forever.
            release_locks=True,
        )
    if lifecycle is TaskLifecycle.PAUSING:
        return _step(
            TaskLifecycle.PAUSED,
            ExecutionCondition.STOPPED,
            "execution completed during pausing",
            changed=True,
            retain_pending=True,
            release_locks=True,
        )
    return _refused(lifecycle, execution, "completion not accepted here")


def _deliverable_accepted(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> LifecycleStep:
    """The one way to ``completed``; idempotent once terminal (L13).

    Acceptance respects physical evidence (#1519): only an execution that has ended may be
    completed, and the condition is kept as recorded instead of being relabelled ``stopped``.
    Accepting a deliverable while the process may still run would retire its routes and release
    its locks on a guess.
    """
    if _is_terminal(lifecycle):
        return _step(lifecycle, execution, "already terminal", changed=False)
    if not execution_ended(execution):
        return _refused(lifecycle, execution, "deliverable acceptance needs an ended execution")
    return _step(
        TaskLifecycle.COMPLETED,
        execution,
        "deliverable accepted",
        changed=True,
        release_locks=True,
        retire_routes=True,
    )


def _failure_accepted(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> LifecycleStep:
    """An accepted failure, terminal and idempotent."""
    if _is_terminal(lifecycle):
        return _step(lifecycle, execution, "already terminal", changed=False)
    return _step(
        TaskLifecycle.FAILED,
        ExecutionCondition.FAILED,
        "failure accepted",
        changed=True,
        release_locks=True,
        retire_routes=True,
    )


def next_step(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    action: LifecycleAction,
) -> LifecycleStep:
    """The step ``action`` produces for this pair; a refusal echoes the pair unchanged."""
    if action is LifecycleAction.START:
        return _start(lifecycle, execution)
    if action is LifecycleAction.RUNNING:
        return _observe(lifecycle, execution, action)
    if action is LifecycleAction.WAITING:
        return _observe(lifecycle, execution, action)
    if action is LifecycleAction.PAUSE:
        return _pause(lifecycle, execution)
    if action is LifecycleAction.STOP_CONFIRMED:
        return _stop_confirmed(lifecycle, execution)
    if action is LifecycleAction.STOP_UNCONFIRMED:
        return _stop_unconfirmed(lifecycle, execution)
    if action is LifecycleAction.RESUME:
        return _resume(lifecycle, execution)
    if action is LifecycleAction.REVOKE:
        return _revoke(lifecycle, execution)
    if action is LifecycleAction.EXECUTION_COMPLETED:
        return _execution_completed(lifecycle, execution)
    if action is LifecycleAction.DELIVERABLE_ACCEPTED:
        return _deliverable_accepted(lifecycle, execution)
    return _failure_accepted(lifecycle, execution)
