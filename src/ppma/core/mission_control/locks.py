"""Resource-lock planning and release rules for handoff §13.3 (ADR-0044 §4).

Locks are all-or-nothing and conflict on canonical keys; an unresolvable resource is treated
conservatively. A lock is released only once the execution that took it has ended: a terminal
lifecycle whose stop was never confirmed is not evidence, because that process may still hold the
resource (#1519). A later start takes such a lock over as a new owner, which is a separate rule in
``operations._lock_block`` (#1994). Pure logic: no I/O, no clock, no randomness, so every rule
here is decidable from its arguments alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ppma.common.mission_protocol import ExecutionCondition, ObservedResource
from ppma.core.mission_control import keys

__all__ = [
    "ENDED_EXECUTION_VALUES",
    "LockConflict",
    "LockDecision",
    "LockHolder",
    "canonical_lock_keys",
    "execution_ended",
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


_ENDED_EXECUTIONS = frozenset({ExecutionCondition.STOPPED, ExecutionCondition.FAILED})
"""Conditions that show the execution is over; every other one may still be running."""


def execution_ended(execution: ExecutionCondition | None) -> bool:
    """Whether the recorded condition is evidence that the execution ended (§13.2, #1519).

    ``unknown`` is not evidence, and neither is a lifecycle: a revoked task whose peer never
    confirmed its stop may still have a live process behind the record.
    """
    return execution in _ENDED_EXECUTIONS


def release_allowed(execution: ExecutionCondition | None) -> bool:
    """Whether a task's locks may be released by the transition that recorded ``execution``.

    Only an ended execution releases its locks (#1519). A terminal lifecycle alone never does,
    so its lock record survives until a stop (or failure) is proven, keeping the resource fenced
    for the process that may still hold it.
    """
    return execution_ended(execution)


ENDED_EXECUTION_VALUES: tuple[str, ...] = tuple(
    condition.value for condition in ExecutionCondition if execution_ended(condition)
)
"""The ended conditions as a committed record spells them, for readers holding raw values."""
