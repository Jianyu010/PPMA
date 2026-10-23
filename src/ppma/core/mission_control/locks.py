"""Resource-lock planning and takeover rules for handoff §13.3 (ADR-0044 §4).

Locks are all-or-nothing and conflict on canonical keys; an unresolvable resource is treated
conservatively; a lock is released only when the task can no longer be running; a new owner epoch
may take over only after the previous termination is confirmed. Pure logic: no I/O, no clock, no
randomness, so every rule here is decidable from its arguments alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ppma.common.mission_protocol import ObservedResource, TaskLifecycle
from ppma.core.mission_control import keys

__all__ = [
    "LockConflict",
    "LockDecision",
    "LockHolder",
    "canonical_lock_keys",
    "may_take_over",
    "plan_locks",
    "release_allowed",
]


@dataclass(frozen=True, slots=True)
class LockHolder:
    """A task that currently holds the canonical lock for one resource."""

    task_id: str
    owner_epoch: int
    canonical_key: str


@dataclass(frozen=True, slots=True)
class LockConflict:
    """One requested key that another task's held key refuses.

    ``unknown_resource`` is set for either side of the pair being ``UNKNOWN_RESOURCE``: an
    unresolvable resource takes the conservative space-wide lock. ``same_task`` marks a pair held
    by the requesting task itself, which is lawful and therefore never reported as a conflict.
    """

    key: str
    held_by_task_id: str
    held_key: str
    unknown_resource: bool
    same_task: bool


@dataclass(frozen=True, slots=True)
class LockDecision:
    """The all-or-nothing outcome of one lock request."""

    task_id: str
    granted: tuple[str, ...]
    conflicts: tuple[LockConflict, ...]

    @property
    def ok(self) -> bool:
        """Whether the whole request was granted; a partial grant is never returned."""
        return not self.conflicts


def _canonical_key(resource: ObservedResource | str) -> str:
    """The one canonical key for a resource, defaulting blank and absent keys to unknown."""
    raw: str | None = resource.canonical_key if isinstance(resource, ObservedResource) else resource
    key = (raw or "").strip()
    return key or keys.UNKNOWN_RESOURCE


def canonical_lock_keys(resources: Sequence[ObservedResource | str]) -> tuple[str, ...]:
    """Normalize resources to unique canonical keys, preserving first-seen order.

    Each resource yields exactly one key; duplicates collapse onto the first position they were
    seen at, so a caller's ordering intent survives normalization.
    """
    ordered: list[str] = []
    for resource in resources:
        key = _canonical_key(resource)
        if key not in ordered:
            ordered.append(key)
    return tuple(ordered)


def plan_locks(wanted: Sequence[str], held: Sequence[LockHolder], *, task_id: str) -> LockDecision:
    """Plan a lock request as all-or-nothing against the currently held locks.

    A wanted key conflicts with every held key it is mutually exclusive with; a holder that is the
    requesting task itself is recorded with ``same_task=True`` and never blocks re-acquisition.
    Conflicts come back ordered by requested key, then holder task id, then held key, so two
    callers that saw the same state report the same decision. ``granted`` carries the normalized
    keys only when nothing conflicts.
    """
    wanted_keys = canonical_lock_keys(wanted)

    candidates: list[LockConflict] = []
    for wanted_key in wanted_keys:
        for holder in held:
            if not keys.locks_conflict(wanted_key, holder.canonical_key):
                continue
            candidates.append(
                LockConflict(
                    key=wanted_key,
                    held_by_task_id=holder.task_id,
                    held_key=holder.canonical_key,
                    unknown_resource=(
                        wanted_key == keys.UNKNOWN_RESOURCE
                        or holder.canonical_key == keys.UNKNOWN_RESOURCE
                    ),
                    same_task=holder.task_id == task_id,
                )
            )

    conflicts = tuple(
        sorted(
            (conflict for conflict in candidates if not conflict.same_task),
            key=lambda conflict: (
                conflict.key,
                conflict.held_by_task_id,
                conflict.held_key,
            ),
        )
    )
    return LockDecision(
        task_id=task_id,
        granted=() if conflicts else wanted_keys,
        conflicts=conflicts,
    )


_TERMINAL_LIFECYCLES = frozenset(
    {TaskLifecycle.REVOKED, TaskLifecycle.COMPLETED, TaskLifecycle.FAILED}
)
"""Lifecycles in which the task can no longer be running, so its locks may be released."""


def release_allowed(lifecycle: TaskLifecycle, *, execution_confirmed_stopped: bool) -> bool:
    """Whether a task's locks may be released.

    A pause only stops issuing new work: while the stop is unconfirmed the old process may still
    hold the resource, so ``pausing``/``paused`` never release. A confirmed stop or a terminal
    lifecycle does.
    """
    if execution_confirmed_stopped:
        return True
    return lifecycle in _TERMINAL_LIFECYCLES


def may_take_over(
    *,
    previous_termination_confirmed: bool,
    new_owner_epoch: int,
    previous_owner_epoch: int,
) -> bool:
    """Whether a new owner epoch may take a lock over from the previous owner.

    Both conditions are required: the previous execution's termination is confirmed, and the new
    epoch is strictly higher, so a stale or equal-epoch writer can never take a live lock.
    """
    if not previous_termination_confirmed:
        return False
    return new_owner_epoch > previous_owner_epoch
