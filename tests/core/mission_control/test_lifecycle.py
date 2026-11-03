"""Acceptance tests for mission lifecycle transitions (handoff doc §13.1, §13.2, §17).

Every handoff acceptance row is covered by a named test: L01 (a start/resume needs a confirmed
stop), L02 (nothing resurrects paused/pausing/terminal), L03 (pause → pausing, only a verified
stop → paused), L04 (an unconfirmed stop never pauses), L12 (revoke is terminal, retires routes,
releases only an ended execution's locks and is idempotent), L13 (``completed`` only via
DELIVERABLE_ACCEPTED, and only for an execution that has ended, #1519).

The full ``(lifecycle x action)`` matrix is asserted against an explicit table built here, and
every refused step is checked to echo its input pair with all effect flags cleared.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.mission_control.lifecycle import (
    LifecycleAction,
    LifecycleStep,
    next_step,
    possibly_live,
    startable,
    terminal,
)

_ACTIONS: tuple[LifecycleAction, ...] = tuple(LifecycleAction)
"""The table's column order; ``test_action_members_and_values_are_stable`` guards it."""

_EXECUTIONS: list[ExecutionCondition | None] = [*ExecutionCondition, None]
"""Every execution condition plus the "nothing recorded yet" case."""

_CANONICAL: dict[TaskLifecycle, ExecutionCondition | None] = {
    TaskLifecycle.READY: None,
    TaskLifecycle.RUNNING: ExecutionCondition.RUNNING,
    TaskLifecycle.WAITING: ExecutionCondition.WAITING,
    TaskLifecycle.PAUSING: ExecutionCondition.RUNNING,
    TaskLifecycle.PAUSED: ExecutionCondition.STOPPED,
    TaskLifecycle.REVOKED: ExecutionCondition.STOPPED,
    TaskLifecycle.COMPLETED: ExecutionCondition.STOPPED,
    TaskLifecycle.FAILED: ExecutionCondition.STOPPED,
}
"""One representative execution per lifecycle for the matrix rows."""

_EXPECTED: dict[TaskLifecycle, tuple[tuple[bool, bool], ...]] = {
    # Expected (accepted, changed) per lifecycle, in _ACTIONS order:
    # start, running, waiting, pause, stop_confirmed, stop_unconfirmed, resume, revoke,
    # execution_completed, deliverable_accepted, failure_accepted.
    TaskLifecycle.READY: (
        (True, True),  # start: never started, nothing to stop first
        (False, False),  # running report: execution was never started
        (False, False),  # waiting report
        (True, True),  # pause: nothing to stop, goes straight to paused
        (True, True),  # stop confirmed before a start: the task failed
        (True, True),  # stop unconfirmed: None -> unknown
        (True, True),  # resume behaves like start
        (True, True),  # revoke
        (False, False),  # execution completed: nothing completed
        (False, False),  # deliverable accepted: no execution ever ran
        (True, True),  # failure accepted
    ),
    TaskLifecycle.RUNNING: (
        (False, False),  # start: already possibly live
        (True, True),  # running report
        (True, True),  # waiting report
        (True, True),  # pause commits pausing
        (True, True),  # stop confirmed with no pause: unexpected death
        (True, True),  # stop unconfirmed: running -> unknown
        (True, False),  # resume: already there
        (True, True),  # revoke
        (True, True),  # execution completed: waits for acceptance
        (False, False),  # deliverable accepted: the execution has not ended
        (True, True),  # failure accepted
    ),
    TaskLifecycle.WAITING: (
        (False, False),  # start: possibly live
        (True, True),  # running report
        (True, True),  # waiting report
        (True, True),  # pause commits pausing
        (True, True),  # unexpected death
        (True, True),  # waiting -> unknown
        (True, False),  # resume: already there
        (True, True),  # revoke
        (True, True),  # execution completed
        (False, False),  # deliverable accepted: the execution has not ended
        (True, True),  # failure accepted
    ),
    TaskLifecycle.PAUSING: (
        (False, False),  # start: pausing never starts
        (True, False),  # running report: observed, lifecycle stays pausing
        (True, True),  # waiting report: condition moved, lifecycle stays pausing
        (True, False),  # pause: already pausing
        (True, True),  # the verified stop reaches paused
        (True, True),  # timeout: stays pausing, condition -> unknown
        (False, False),  # resume during pausing
        (True, True),  # revoke
        (True, True),  # execution completed during pausing reaches paused
        (False, False),  # deliverable accepted: the execution has not ended
        (True, True),  # failure accepted
    ),
    TaskLifecycle.PAUSED: (
        (True, True),  # start: confirmed stopped, so start is lawful
        (False, False),  # a late running report never resurrects a paused task
        (False, False),  # a late waiting report
        (True, False),  # pause: already paused
        (True, False),  # stop confirmed: execution is already stopped
        (True, True),  # stop unconfirmed: stopped -> unknown
        (True, True),  # resume: confirmed stopped, so resume is lawful
        (True, True),  # revoke
        (False, False),  # execution completed: a paused task did not complete
        (True, True),  # deliverable accepted
        (True, True),  # failure accepted
    ),
    TaskLifecycle.REVOKED: (
        (False, False),  # start after revoke
        (False, False),  # running report after revoke
        (False, False),  # waiting report after revoke
        (False, False),  # pause after revoke
        (False, False),  # stop confirmed after revoke
        (True, True),  # stop unconfirmed: always accepted, stopped -> unknown
        (False, False),  # resume after revoke
        (True, False),  # revoke is idempotent
        (False, False),  # execution completed after revoke
        (True, False),  # deliverable accepted on a terminal task
        (True, False),  # failure accepted on a terminal task
    ),
    TaskLifecycle.COMPLETED: (
        (False, False),
        (False, False),
        (False, False),
        (False, False),
        (False, False),
        (True, True),
        (False, False),
        (True, False),
        (False, False),
        (True, False),
        (True, False),
    ),
    TaskLifecycle.FAILED: (
        (False, False),
        (False, False),
        (False, False),
        (False, False),
        (False, False),
        (True, True),
        (False, False),
        (True, False),
        (False, False),
        (True, False),
        (True, False),
    ),
}

_TERMINAL_LIFECYCLES: tuple[TaskLifecycle, ...] = (
    TaskLifecycle.REVOKED,
    TaskLifecycle.COMPLETED,
    TaskLifecycle.FAILED,
)

_STEP_FIELDS: tuple[str, ...] = (
    "accepted",
    "changed",
    "lifecycle",
    "execution",
    "reason",
    "accept_new_input",
    "retain_pending",
    "release_locks",
    "retire_routes",
)


def _no_effect_flags(step: LifecycleStep) -> bool:
    """Whether every effect flag on ``step`` is clear."""
    return not (
        step.accept_new_input or step.retain_pending or step.release_locks or step.retire_routes
    )


def _assert_refused(
    step: LifecycleStep,
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
) -> None:
    """A refused step keeps the input pair unchanged, explains itself and clears every flag."""
    assert step.accepted is False
    assert step.changed is False
    assert step.lifecycle is lifecycle
    assert step.execution is execution
    assert step.reason
    assert step.reason == step.reason.lower()
    assert _no_effect_flags(step)


# ------------------------------------------------------------------ public shape


def test_action_members_and_values_are_stable() -> None:
    """The public action names and wire values are the handoff contract."""
    assert tuple((action.name, action.value) for action in LifecycleAction) == (
        ("START", "start"),
        ("RUNNING", "running"),
        ("WAITING", "waiting"),
        ("PAUSE", "pause"),
        ("STOP_CONFIRMED", "stop_confirmed"),
        ("STOP_UNCONFIRMED", "stop_unconfirmed"),
        ("RESUME", "resume"),
        ("REVOKE", "revoke"),
        ("EXECUTION_COMPLETED", "execution_completed"),
        ("DELIVERABLE_ACCEPTED", "deliverable_accepted"),
        ("FAILURE_ACCEPTED", "failure_accepted"),
    )


def test_lifecycle_step_is_a_frozen_slotted_record() -> None:
    """A step is an immutable value: callers read it and commit it, never edit it."""
    step = next_step(TaskLifecycle.READY, None, LifecycleAction.START)
    assert tuple(step.__slots__) == _STEP_FIELDS
    with pytest.raises(FrozenInstanceError):
        step.reason = "mutated"  # type: ignore[misc]  # frozen record: assignment must raise


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
def test_terminal_answers_for_every_lifecycle(lifecycle: TaskLifecycle) -> None:
    """#1519: the settled set is asked, never re-declared, by anything that must not move it."""
    assert terminal(lifecycle) is (lifecycle in _TERMINAL_LIFECYCLES)


# ------------------------------------------------------------------ L01


def test_l01_startable_requires_no_live_binding() -> None:
    """L01: startable is lawful only in ready/paused and only while no binding is live."""
    assert startable(TaskLifecycle.READY, binding_live=False) is True
    assert startable(TaskLifecycle.PAUSED, binding_live=False) is True
    for lifecycle in (
        TaskLifecycle.RUNNING,
        TaskLifecycle.WAITING,
        TaskLifecycle.PAUSING,
        TaskLifecycle.REVOKED,
        TaskLifecycle.COMPLETED,
        TaskLifecycle.FAILED,
    ):
        assert startable(lifecycle, binding_live=False) is False
    assert startable(TaskLifecycle.READY, binding_live=True) is False
    assert startable(TaskLifecycle.PAUSED, binding_live=True) is False


@pytest.mark.parametrize(
    ("lifecycle", "execution", "accepted"),
    [
        (TaskLifecycle.READY, None, True),
        (TaskLifecycle.READY, ExecutionCondition.STOPPED, True),
        (TaskLifecycle.READY, ExecutionCondition.STARTING, False),
        (TaskLifecycle.READY, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, True),
        (TaskLifecycle.PAUSED, None, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING, False),
        (TaskLifecycle.REVOKED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.COMPLETED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.FAILED, ExecutionCondition.STOPPED, False),
    ],
)
def test_l01_start_needs_a_confirmed_stop(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    accepted: bool,
) -> None:
    """L01: START is lawful only when the previous execution is confirmed stopped."""
    step = next_step(lifecycle, execution, LifecycleAction.START)
    if not accepted:
        _assert_refused(step, lifecycle, execution)
        return
    assert step.accepted is True
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.RUNNING
    assert step.execution is ExecutionCondition.STARTING
    assert step.accept_new_input is False
    assert step.retain_pending is True
    assert step.release_locks is False
    assert step.retire_routes is False


@pytest.mark.parametrize(
    ("lifecycle", "execution", "accepted"),
    [
        (TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, True),
        (TaskLifecycle.PAUSED, None, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, True),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING, True),
        (TaskLifecycle.READY, None, True),
        (TaskLifecycle.READY, ExecutionCondition.STARTING, False),
        (TaskLifecycle.REVOKED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.COMPLETED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.FAILED, ExecutionCondition.STOPPED, False),
    ],
)
def test_l01_resume_needs_a_confirmed_stop(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    accepted: bool,
) -> None:
    """L01: RESUME from paused needs a confirmed stop; elsewhere it is idempotent or refused."""
    step = next_step(lifecycle, execution, LifecycleAction.RESUME)
    if not accepted:
        _assert_refused(step, lifecycle, execution)
        return
    assert step.accepted is True
    if lifecycle in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
        assert step.changed is False
        assert step.lifecycle is lifecycle
        assert step.execution is execution
        return
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.RUNNING
    assert step.execution is ExecutionCondition.STARTING
    assert step.accept_new_input is False
    assert step.retain_pending is True


# ------------------------------------------------------------------ L02


@pytest.mark.parametrize(
    "action",
    [LifecycleAction.RUNNING, LifecycleAction.WAITING, LifecycleAction.EXECUTION_COMPLETED],
)
@pytest.mark.parametrize("lifecycle", _TERMINAL_LIFECYCLES)
def test_l02_terminal_tasks_never_resurrect(
    lifecycle: TaskLifecycle, action: LifecycleAction
) -> None:
    """L02: a late report or completion never resurrects a terminal task."""
    step = next_step(lifecycle, ExecutionCondition.STOPPED, action)
    _assert_refused(step, lifecycle, ExecutionCondition.STOPPED)


@pytest.mark.parametrize(
    "action",
    [LifecycleAction.RUNNING, LifecycleAction.WAITING, LifecycleAction.EXECUTION_COMPLETED],
)
def test_l02_paused_tasks_never_resurrect(action: LifecycleAction) -> None:
    """L02: a paused task accepts no observation and is not completed by a late report."""
    step = next_step(TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, action)
    _assert_refused(step, TaskLifecycle.PAUSED, ExecutionCondition.STOPPED)


@pytest.mark.parametrize("action", [LifecycleAction.RUNNING, LifecycleAction.WAITING])
def test_l02_pausing_observation_stays_pausing(action: LifecycleAction) -> None:
    """L02/L03: while pausing an observation is recorded but never cancels the pause."""
    step = next_step(TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, action)
    assert step.accepted is True
    assert step.lifecycle is TaskLifecycle.PAUSING
    assert step.execution is ExecutionCondition(action.value)
    assert step.accept_new_input is False
    assert step.changed is (action is LifecycleAction.WAITING)


def test_l02_pausing_completion_reaches_paused_not_completed() -> None:
    """L02/L13: a completion during pausing lands in paused, never in completed."""
    step = next_step(
        TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, LifecycleAction.EXECUTION_COMPLETED
    )
    assert step.accepted is True
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.PAUSED
    assert step.execution is ExecutionCondition.STOPPED
    assert step.release_locks is True
    assert step.retain_pending is True


# ------------------------------------------------------------------ L03


@pytest.mark.parametrize(
    ("lifecycle", "execution"),
    [
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING),
        (TaskLifecycle.RUNNING, ExecutionCondition.STARTING),
    ],
)
def test_l03_pause_commits_to_pausing(
    lifecycle: TaskLifecycle, execution: ExecutionCondition
) -> None:
    """L03: pausing a live execution commits ``pausing``; the condition is left alone."""
    step = next_step(lifecycle, execution, LifecycleAction.PAUSE)
    assert step.accepted is True
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.PAUSING
    assert step.execution is execution
    assert step.accept_new_input is False
    assert step.retain_pending is True
    assert step.release_locks is False
    assert step.retire_routes is False


def test_l03_only_a_verified_stop_reaches_paused() -> None:
    """L03: only accepted stop evidence moves pausing to paused."""
    step = next_step(
        TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, LifecycleAction.STOP_CONFIRMED
    )
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.PAUSED
    assert step.execution is ExecutionCondition.STOPPED
    assert step.retain_pending is True
    assert step.release_locks is True
    assert step.retire_routes is False
    assert (
        next_step(
            TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, LifecycleAction.RUNNING
        ).lifecycle
        is TaskLifecycle.PAUSING
    )
    assert (
        next_step(
            TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, LifecycleAction.PAUSE
        ).lifecycle
        is TaskLifecycle.PAUSING
    )


def test_l03_pause_with_nothing_to_stop_is_directly_paused() -> None:
    """L03: a never-started task, or one already confirmed stopped, skips pausing."""
    never_started = next_step(TaskLifecycle.READY, None, LifecycleAction.PAUSE)
    assert (never_started.accepted, never_started.changed) == (True, True)
    assert never_started.lifecycle is TaskLifecycle.PAUSED
    assert never_started.execution is None
    assert never_started.retain_pending is True

    already_dead = next_step(
        TaskLifecycle.RUNNING, ExecutionCondition.STOPPED, LifecycleAction.PAUSE
    )
    assert already_dead.lifecycle is TaskLifecycle.PAUSED
    assert already_dead.execution is ExecutionCondition.STOPPED


def test_l03_a_pause_of_an_ended_execution_releases_its_locks() -> None:
    """L03: the verified stop a pause skips ``pausing`` for is still a verified stop.

    A status line can prove the end while the task keeps running (#1519), and the status path
    deliberately records evidence without releasing anything. Pausing that pair is the step that
    settles it, so the dead execution's lock goes with it — otherwise the resource stays locked by
    a task that is not running, and nothing but a resume or a revoke would ever free it. A failure
    is as ended as a stop, and the step keeps the condition the record already carries, so a pause
    never relabels a failure as a stop (#1519 F9).
    """
    step = next_step(TaskLifecycle.RUNNING, ExecutionCondition.STOPPED, LifecycleAction.PAUSE)
    assert step.lifecycle is TaskLifecycle.PAUSED
    assert step.release_locks is True
    failed = next_step(TaskLifecycle.RUNNING, ExecutionCondition.FAILED, LifecycleAction.PAUSE)
    assert failed.lifecycle is TaskLifecycle.PAUSED, "a failure ended the execution too"
    assert failed.execution is ExecutionCondition.FAILED, "the recorded end stays what it was"
    assert failed.release_locks is True
    never_started = next_step(TaskLifecycle.READY, None, LifecycleAction.PAUSE)
    assert never_started.release_locks is False, "nothing ran, so there is no lock to release"


def test_l01_a_pause_after_a_proven_failure_can_resume_or_start_again() -> None:
    """A failure ended the execution too, so the pause it leaves is a resumable one (L01).

    ``_pause`` keeps the recorded end, which for a status line that proved a failure is
    ``failed``. The start and resume rules must read that as ended, or the pause it just wrote is
    a pair no owner operation accepts again (#1519 F10).
    """
    assert possibly_live(TaskLifecycle.PAUSED, ExecutionCondition.FAILED) is False
    for action in (LifecycleAction.RESUME, LifecycleAction.START):
        step = next_step(TaskLifecycle.PAUSED, ExecutionCondition.FAILED, action)
        assert step.accepted is True, f"{action.value} accepts a paused task that failed"
        assert step.lifecycle is TaskLifecycle.RUNNING
    assert possibly_live(TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN) is True, (
        "an unconfirmed stop still blocks a fresh start"
    )


@pytest.mark.parametrize("lifecycle", _TERMINAL_LIFECYCLES)
def test_l03_pause_on_terminal_is_refused(lifecycle: TaskLifecycle) -> None:
    """L03: a terminal task cannot be paused."""
    _assert_refused(
        next_step(lifecycle, ExecutionCondition.STOPPED, LifecycleAction.PAUSE),
        lifecycle,
        ExecutionCondition.STOPPED,
    )


def test_l03_stop_confirmed_without_a_pause_fails_the_task() -> None:
    """L03/L04: an unexpected death fails the task and releases its locks."""
    for lifecycle, execution in (
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING),
    ):
        step = next_step(lifecycle, execution, LifecycleAction.STOP_CONFIRMED)
        assert step.accepted is True
        assert step.changed is True
        assert step.lifecycle is TaskLifecycle.FAILED
        assert step.execution is ExecutionCondition.STOPPED
        assert step.release_locks is True
        assert step.retain_pending is False


def test_l03_stop_confirmed_before_a_start_fails_the_task() -> None:
    """L03: a verified stop on a never-started task is accepted and fails it."""
    step = next_step(TaskLifecycle.READY, None, LifecycleAction.STOP_CONFIRMED)
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.FAILED
    assert step.execution is ExecutionCondition.STOPPED
    assert step.release_locks is True


def test_l03_stop_confirmed_on_a_paused_task_only_moves_the_condition() -> None:
    """L03: from paused, the step changes only when the execution moves to stopped."""
    already = next_step(
        TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, LifecycleAction.STOP_CONFIRMED
    )
    assert (already.accepted, already.changed) == (True, False)
    assert already.lifecycle is TaskLifecycle.PAUSED
    assert already.release_locks is False

    moved = next_step(
        TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN, LifecycleAction.STOP_CONFIRMED
    )
    assert (moved.accepted, moved.changed) == (True, True)
    assert moved.lifecycle is TaskLifecycle.PAUSED
    assert moved.execution is ExecutionCondition.STOPPED
    assert moved.release_locks is True


# ------------------------------------------------------------------ L04


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
@pytest.mark.parametrize("execution", tuple(ExecutionCondition))
def test_l04_stop_unconfirmed_never_pauses(
    lifecycle: TaskLifecycle, execution: ExecutionCondition
) -> None:
    """L04: a timeout is not a stop: the lifecycle is held and never becomes paused."""
    step = next_step(lifecycle, execution, LifecycleAction.STOP_UNCONFIRMED)
    assert step.accepted is True
    assert step.lifecycle is lifecycle
    assert step.execution is ExecutionCondition.UNKNOWN
    assert step.changed is (execution is not ExecutionCondition.UNKNOWN)
    assert _no_effect_flags(step)


def test_l04_timeout_during_pausing_stays_pausing() -> None:
    """L04: a pause whose stop times out stays ``pausing``, not ``paused``."""
    step = next_step(
        TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, LifecycleAction.STOP_UNCONFIRMED
    )
    assert step.accepted is True
    assert step.changed is True
    assert step.lifecycle is TaskLifecycle.PAUSING
    assert step.execution is ExecutionCondition.UNKNOWN


def test_l04_timeout_on_a_running_task_stays_running() -> None:
    """L04: the timeout only marks the condition unknown; the task is still running."""
    step = next_step(
        TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, LifecycleAction.STOP_UNCONFIRMED
    )
    assert step.lifecycle is TaskLifecycle.RUNNING
    assert step.execution is ExecutionCondition.UNKNOWN


# ------------------------------------------------------------------ L12


@pytest.mark.parametrize(
    ("lifecycle", "execution", "releases"),
    [
        (TaskLifecycle.READY, None, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING, False),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, True),
        (TaskLifecycle.PAUSING, ExecutionCondition.FAILED, True),
    ],
)
def test_l12_revoke_is_terminal_and_retires_routes(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None, releases: bool
) -> None:
    """L12: a revoke is terminal, disposes input and retires routes.

    Locks go only when the recorded execution shows it ended (#1519): an unconfirmed stop may
    still hold the resource, so its lock record survives the revoke.
    """
    step = next_step(lifecycle, execution, LifecycleAction.REVOKE)
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.REVOKED
    assert step.accept_new_input is False
    assert step.retain_pending is False
    assert step.release_locks is releases
    assert step.retire_routes is True


def test_l12_revoke_keeps_an_ended_condition_and_unknowns_the_rest() -> None:
    """L12: a stopped or failed execution stays recorded; anything else becomes unknown."""
    assert (
        next_step(
            TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, LifecycleAction.REVOKE
        ).execution
        is ExecutionCondition.STOPPED
    )
    assert (
        next_step(
            TaskLifecycle.PAUSING, ExecutionCondition.FAILED, LifecycleAction.REVOKE
        ).execution
        is ExecutionCondition.FAILED
    )
    assert (
        next_step(
            TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, LifecycleAction.REVOKE
        ).execution
        is ExecutionCondition.UNKNOWN
    )
    assert (
        next_step(TaskLifecycle.READY, None, LifecycleAction.REVOKE).execution
        is ExecutionCondition.UNKNOWN
    )
    assert (
        next_step(
            TaskLifecycle.PAUSING, ExecutionCondition.UNKNOWN, LifecycleAction.REVOKE
        ).execution
        is ExecutionCondition.UNKNOWN
    )


@pytest.mark.parametrize(
    ("execution", "releases"),
    [
        (ExecutionCondition.STOPPED, True),
        (ExecutionCondition.FAILED, True),
        (ExecutionCondition.UNKNOWN, False),
        (ExecutionCondition.RUNNING, False),
    ],
)
def test_l12_repeated_revoke_never_moves_the_pair_or_releases_without_evidence(
    execution: ExecutionCondition, releases: bool
) -> None:
    """L12: revoking a terminal task is accepted and changes nothing.

    A later result that proves the stop still settles the lock (#1519): the step reports the
    release the proof allows, while the pair stays where the first revoke left it.
    """
    step = next_step(TaskLifecycle.REVOKED, execution, LifecycleAction.REVOKE)
    assert (step.accepted, step.changed) == (True, False)
    assert step.lifecycle is TaskLifecycle.REVOKED
    assert step.execution is execution
    assert step.release_locks is releases
    assert step.retire_routes is False
    assert step.accept_new_input is False
    assert step.retain_pending is False


@pytest.mark.parametrize("lifecycle", _TERMINAL_LIFECYCLES)
@pytest.mark.parametrize(
    "action",
    [LifecycleAction.DELIVERABLE_ACCEPTED, LifecycleAction.FAILURE_ACCEPTED],
)
def test_l12_l13_terminal_dispositions_are_idempotent(
    lifecycle: TaskLifecycle, action: LifecycleAction
) -> None:
    """L12/L13: an accepted disposition on an already-terminal task repeats no effect."""
    step = next_step(lifecycle, ExecutionCondition.STOPPED, action)
    assert (step.accepted, step.changed) == (True, False)
    assert step.lifecycle is lifecycle
    assert step.execution is ExecutionCondition.STOPPED
    assert _no_effect_flags(step)


# ------------------------------------------------------------------ L13


def test_l13_execution_completion_is_not_acceptance() -> None:
    """L13: a finished execution waits for acceptance; it never completes the task."""
    for lifecycle, execution in (
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING),
    ):
        step = next_step(lifecycle, execution, LifecycleAction.EXECUTION_COMPLETED)
        assert (step.accepted, step.changed) == (True, True)
        assert step.lifecycle is TaskLifecycle.WAITING
        assert step.execution is ExecutionCondition.STOPPED
        assert step.retain_pending is True
        assert step.retire_routes is False


def test_l13_a_completion_already_recorded_changes_nothing() -> None:
    """A repeated completion report moves nothing, as a repeated control does not (#1519)."""
    step = next_step(
        TaskLifecycle.WAITING, ExecutionCondition.STOPPED, LifecycleAction.EXECUTION_COMPLETED
    )
    assert (step.accepted, step.changed) == (True, False)
    assert step.lifecycle is TaskLifecycle.WAITING
    assert step.execution is ExecutionCondition.STOPPED
    assert step.reason


def test_l13_a_completed_execution_releases_its_locks() -> None:
    """The step settles the execution as ended, so its lock goes now, not at acceptance.

    A watch that keeps the task keeps it as a review cycle, not as a second owner of a resource
    whose execution is already over (§13.2, #1519).
    """
    for lifecycle, execution in (
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING),
        (TaskLifecycle.WAITING, ExecutionCondition.STOPPED),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING),
    ):
        step = next_step(lifecycle, execution, LifecycleAction.EXECUTION_COMPLETED)
        assert step.release_locks is True, (lifecycle, execution)


@pytest.mark.parametrize(
    ("lifecycle", "execution"),
    [
        (TaskLifecycle.READY, None),
        (TaskLifecycle.PAUSED, ExecutionCondition.STOPPED),
        (TaskLifecycle.REVOKED, ExecutionCondition.STOPPED),
        (TaskLifecycle.COMPLETED, ExecutionCondition.STOPPED),
        (TaskLifecycle.FAILED, ExecutionCondition.STOPPED),
    ],
)
def test_l13_completion_report_is_refused_outside_running(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> None:
    """L13: only a running/waiting/pausing task may report completion."""
    _assert_refused(
        next_step(lifecycle, execution, LifecycleAction.EXECUTION_COMPLETED),
        lifecycle,
        execution,
    )


def test_l13_deliverable_acceptance_completes_a_waiting_task() -> None:
    """L13: ``completed`` is reached by accepting the deliverable, and only then."""
    step = next_step(
        TaskLifecycle.WAITING, ExecutionCondition.STOPPED, LifecycleAction.DELIVERABLE_ACCEPTED
    )
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.COMPLETED
    assert step.execution is ExecutionCondition.STOPPED
    assert step.accept_new_input is False
    assert step.retain_pending is False
    assert step.release_locks is True
    assert step.retire_routes is True


@pytest.mark.parametrize(
    ("lifecycle", "execution"),
    [
        (TaskLifecycle.READY, None),
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING),
        (TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN),
        (TaskLifecycle.READY, ExecutionCondition.UNKNOWN),
    ],
)
def test_l13_deliverable_acceptance_needs_an_ended_execution(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> None:
    """L13/#1519: acceptance never fabricates a stop or releases a possibly live execution.

    A deliverable may exist while the process still runs (or its end was never confirmed).
    Completing the task there would retire its routes and release its locks on a guess, so the
    step is refused and the pair is echoed unchanged.
    """
    _assert_refused(
        next_step(lifecycle, execution, LifecycleAction.DELIVERABLE_ACCEPTED),
        lifecycle,
        execution,
    )


def test_l13_deliverable_acceptance_keeps_a_failed_execution_record() -> None:
    """L13/#1519: an ended execution is recorded as it ended, not relabelled ``stopped``."""
    step = next_step(
        TaskLifecycle.PAUSED, ExecutionCondition.FAILED, LifecycleAction.DELIVERABLE_ACCEPTED
    )
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.COMPLETED
    assert step.execution is ExecutionCondition.FAILED
    assert step.release_locks is True
    assert step.retire_routes is True


def test_l13_failure_acceptance_fails_a_task() -> None:
    """L13: an accepted failure is terminal and releases everything."""
    step = next_step(
        TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, LifecycleAction.FAILURE_ACCEPTED
    )
    assert (step.accepted, step.changed) == (True, True)
    assert step.lifecycle is TaskLifecycle.FAILED
    assert step.execution is ExecutionCondition.FAILED
    assert step.retain_pending is False
    assert step.release_locks is True
    assert step.retire_routes is True


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
@pytest.mark.parametrize("execution", _EXECUTIONS)
@pytest.mark.parametrize("action", _ACTIONS)
def test_l13_no_action_completes_a_task_except_deliverable_acceptance(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    action: LifecycleAction,
) -> None:
    """L13: over every input the only action that *reaches* ``completed`` is acceptance."""
    step = next_step(lifecycle, execution, action)
    reached_completed = (
        lifecycle is not TaskLifecycle.COMPLETED and step.lifecycle is TaskLifecycle.COMPLETED
    )
    if reached_completed:
        assert step.changed is True
        assert action is LifecycleAction.DELIVERABLE_ACCEPTED


# ------------------------------------------------------------------ possibly_live


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
def test_possibly_live_is_false_for_a_confirmed_stop(lifecycle: TaskLifecycle) -> None:
    """A confirmed stop is never possibly live, whatever the lifecycle says."""
    assert possibly_live(lifecycle, ExecutionCondition.STOPPED) is False


@pytest.mark.parametrize("lifecycle", _TERMINAL_LIFECYCLES)
@pytest.mark.parametrize(
    "execution",
    [
        ExecutionCondition.STARTING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.WAITING,
        ExecutionCondition.FAILED,
        ExecutionCondition.UNKNOWN,
    ],
)
def test_possibly_live_is_false_for_terminal_lifecycles(
    lifecycle: TaskLifecycle, execution: ExecutionCondition
) -> None:
    """A terminal task is never possibly live, even with an ``unknown`` execution."""
    assert possibly_live(lifecycle, execution) is False


def test_possibly_live_ready_without_a_start_is_not_live() -> None:
    """A ready task that never started is not possibly live."""
    assert possibly_live(TaskLifecycle.READY, None) is False


@pytest.mark.parametrize(
    ("lifecycle", "execution"),
    [
        (TaskLifecycle.READY, ExecutionCondition.STARTING),
        (TaskLifecycle.READY, ExecutionCondition.UNKNOWN),
        (TaskLifecycle.PAUSED, None),
        (TaskLifecycle.PAUSED, ExecutionCondition.UNKNOWN),
        (TaskLifecycle.PAUSED, ExecutionCondition.RUNNING),
        (TaskLifecycle.RUNNING, ExecutionCondition.UNKNOWN),
        (TaskLifecycle.PAUSING, ExecutionCondition.UNKNOWN),
        (TaskLifecycle.WAITING, ExecutionCondition.STARTING),
    ],
)
def test_possibly_live_otherwise(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None
) -> None:
    """Everything else may still be running; ``unknown`` always counts as possibly live."""
    assert possibly_live(lifecycle, execution) is True


# ------------------------------------------------------------------ the full matrix


def test_matrix_is_complete() -> None:
    """The explicit table covers every lifecycle with a pair for every action."""
    assert set(_EXPECTED) == set(TaskLifecycle)
    assert set(_CANONICAL) == set(TaskLifecycle)
    for row in _EXPECTED.values():
        assert len(row) == len(_ACTIONS)


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
@pytest.mark.parametrize("action", _ACTIONS)
def test_full_lifecycle_action_matrix(lifecycle: TaskLifecycle, action: LifecycleAction) -> None:
    """Every (lifecycle x action) pair: accepted/changed match the explicit table."""
    execution = _CANONICAL[lifecycle]
    accepted, changed = _EXPECTED[lifecycle][_ACTIONS.index(action)]
    step = next_step(lifecycle, execution, action)

    assert (step.accepted, step.changed) == (accepted, changed)
    assert step.reason
    assert step.reason == step.reason.lower()
    if not accepted:
        _assert_refused(step, lifecycle, execution)
        return
    assert step.lifecycle in set(TaskLifecycle)
    assert step.execution is None or step.execution in set(ExecutionCondition)
    # New input is permitted only for a live running/waiting task.
    assert step.accept_new_input is False or step.lifecycle in (
        TaskLifecycle.RUNNING,
        TaskLifecycle.WAITING,
    )


# ------------------------------------------------------------------ replay safety


@pytest.mark.parametrize("lifecycle", tuple(TaskLifecycle))
@pytest.mark.parametrize("execution", _EXECUTIONS)
@pytest.mark.parametrize("action", _ACTIONS)
def test_applying_an_action_twice_never_moves_the_pair_again(
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    action: LifecycleAction,
) -> None:
    """At-least-once delivery: the second identical action is answered, never applied again.

    Every inbound control may arrive twice (spec §5), so the step a second delivery produces must
    land on the very pair the first one reached. A first application that changed nothing and a
    refusal are both covered: the pair simply stays where it was.
    """
    first = next_step(lifecycle, execution, action)
    second = next_step(first.lifecycle, first.execution, action)

    assert (second.lifecycle, second.execution) == (first.lifecycle, first.execution)
