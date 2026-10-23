"""Bounded mission-input replay (handoff doc §14.1, §15 and §18).

This module holds the pure decisions the Core needs around one task's input stream: which phase
an input has verifiably reached, how long to back off before retrying, how large a batch of the
pending backlog may be scanned, whether a freshly installed route may join live delivery, which
repeat observations collapse into one, what an owner's status claim is worth against the current
execution binding, when an owner becomes suspect, and how far an unconfirmed stop may be pursued.

Three facts stay separate throughout (handoff §15): a delivery **ACK** says an inbox took the
message; **input** says the input was registered; **retry** says a delivery must be attempted
again. None of them is processing evidence, so an ACK never advances a phase and a failed input is
re-opened by a retry rather than by an acknowledgement.

Everything here is pure logic: no I/O, no clock reads (every ``datetime`` arrives as an argument),
no randomness, so each decision is testable without a peer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from ppma.common.mission_protocol import (
    ExecutionBinding,
    ExecutionCondition,
    InputPhase,
    TaskLifecycle,
)

__all__ = [
    "COALESCE_WINDOW_SECONDS",
    "INSPECT_INTERVAL_SECONDS",
    "LIVENESS_COMPACT_SECONDS",
    "MAX_INSPECTS",
    "PENDING_CAP",
    "RETRY_DELAYS",
    "RETRY_INTERVAL",
    "STOP_CONFIRM_SECONDS",
    "SUSPECT_AFTER_SECONDS",
    "Claim",
    "ClaimVerdict",
    "InputObservation",
    "Liveness",
    "PhaseStep",
    "ScanWindow",
    "StopAction",
    "StopProgress",
    "advance_phase",
    "claim_verdict",
    "coalesced_event_ids",
    "joins_live",
    "liveness_window",
    "may_coalesce",
    "retry_delay",
    "scan_room",
    "scan_window",
    "stop_progress",
]

PENDING_CAP = 1000
"""Most pending inputs one route batch admits; a larger backlog is drained in bounded batches."""

RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
"""The retry ladder, indexed by attempt count."""

RETRY_INTERVAL = 30.0
"""The steady interval once the retry ladder is exhausted."""

COALESCE_WINDOW_SECONDS = 5.0
"""The debounce window for collapsing a repeated observation of the same resource and version."""

LIVENESS_COMPACT_SECONDS = 30.0
"""How long after the last liveness signal a compaction becomes due."""

SUSPECT_AFTER_SECONDS = 90.0
"""How long after the last liveness signal an owner becomes suspect."""

STOP_CONFIRM_SECONDS = 30.0
"""How long a stop request waits for confirmation before an inspection is due."""

INSPECT_INTERVAL_SECONDS = 10.0
"""The spacing between successive stop inspections."""

MAX_INSPECTS = 3
"""How many inspections an unconfirmed stop gets before it is abandoned."""


class ClaimVerdict(StrEnum):
    """What one owner claim is worth against the current execution binding."""

    ACCEPTED = "accepted"
    """The claim matches the current binding and advances its sequence."""

    SUPERSEDED = "superseded"
    """An older epoch or pair: recordable against its original attempt, never the authority."""

    STALE_SEQUENCE = "stale_sequence"
    """The same pair, carrying an older status sequence."""

    UNVERIFIED = "unverified"
    """Nothing trustworthy to check the claim against."""


@dataclass(frozen=True, slots=True)
class Claim:
    """A status claim an owner makes about one dispatch attempt."""

    owner_epoch: int
    dispatch_id: str
    attempt_id: str
    status_sequence: int


@dataclass(frozen=True, slots=True)
class PhaseStep:
    """The outcome of trying to advance one input's phase."""

    accepted: bool
    changed: bool
    phase: InputPhase
    reason: str


@dataclass(frozen=True, slots=True)
class ScanWindow:
    """A bounded window over the input backlog: where to start and how much may be scanned."""

    after: int
    limit: int

    @property
    def empty(self) -> bool:
        """Whether nothing may be scanned now."""
        return self.limit <= 0


@dataclass(frozen=True, slots=True)
class Liveness:
    """The deadlines one liveness signal sets."""

    compact_due_at: datetime
    suspect_at: datetime


class StopAction(StrEnum):
    """What to do about a stop that has not been confirmed."""

    WAIT = "wait"
    """Still inside the confirmation window."""

    INSPECT = "inspect"
    """The confirmation window expired and an inspection is due."""

    GIVE_UP = "give_up"
    """Inspections are exhausted; never report a stop."""


@dataclass(frozen=True, slots=True)
class StopProgress:
    """How far an unconfirmed stop has been pursued."""

    action: StopAction
    inspects_used: int
    reason: str


@dataclass(frozen=True, slots=True)
class InputObservation:
    """One recorded observation of a resource version, with when it was seen."""

    event_id: str
    kind: str
    resource_id: str
    version: str
    at: datetime


def advance_phase(
    phase: InputPhase,
    *,
    processing_evidence: bool = False,
    receipts_verified: bool = False,
    failed: bool = False,
) -> PhaseStep:
    """Advance an input's phase from verifiable evidence only.

    A delivery ACK is deliberately not a parameter: an ACK says an inbox took the message, never
    that the input was processed, so it cannot move a phase. ``receipts_verified`` alone is not
    enough either; only ``processing_evidence`` together with verified receipts reaches
    ``PROCESSED``.
    """
    if phase is InputPhase.PROCESSED:
        return PhaseStep(False, False, InputPhase.PROCESSED, "processed is terminal")
    if failed:
        if phase is InputPhase.FAILED:
            return PhaseStep(False, False, InputPhase.FAILED, "already failed")
        return PhaseStep(True, True, InputPhase.FAILED, "failure evidence")
    if phase is InputPhase.FAILED:
        return PhaseStep(True, True, InputPhase.RECEIVED, "a retry re-opens the input")
    if processing_evidence and receipts_verified:
        return PhaseStep(True, True, InputPhase.PROCESSED, "processing evidence, receipts verified")
    if processing_evidence:
        return PhaseStep(True, True, InputPhase.PROCESSING, "processing evidence")
    return PhaseStep(False, False, phase, "no verifiable evidence")


def retry_delay(attempts: int) -> float:
    """The delay before the next delivery attempt, given how many attempts already failed."""
    if attempts <= 0:
        return RETRY_DELAYS[0]
    if attempts >= len(RETRY_DELAYS):
        return RETRY_INTERVAL
    return RETRY_DELAYS[attempts - 1]


def scan_room(registered: int, *, cap: int = PENDING_CAP) -> int:
    """How many further pending inputs the cap still admits; never negative."""
    return max(0, cap - registered)


def scan_window(boundary: int, cursor: int, *, room: int) -> ScanWindow:
    """The next bounded batch a route may scan, so a backlog can never deadlock the install.

    A ``limit`` of 0 means nothing may be scanned now, and more than ``PENDING_CAP`` pending
    inputs are drained in bounded batches rather than refused.
    """
    return ScanWindow(after=cursor, limit=max(0, min(room, boundary - cursor)))


def joins_live(lifecycle: TaskLifecycle, execution: ExecutionCondition | None) -> bool:
    """Whether a newly installed route may join live delivery.

    ``pausing``/``paused`` never join live, so an installed route keeps its backlog for replay
    instead of racing a task that is being stopped.
    """
    if lifecycle not in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
        return False
    return execution in (
        ExecutionCondition.STARTING,
        ExecutionCondition.RUNNING,
        ExecutionCondition.WAITING,
    )


def may_coalesce(
    one: InputObservation,
    other: InputObservation,
    *,
    window: float = COALESCE_WINDOW_SECONDS,
) -> bool:
    """Whether the later observation ``other`` collapses into the kept earlier ``one``.

    The debounce rule of §15: the same exact resource and version, observed again by a different
    event inside the window.
    """
    if one.kind != other.kind or one.resource_id != other.resource_id:
        return False
    if not one.resource_id or not other.resource_id:
        return False
    if one.version != other.version or one.event_id == other.event_id:
        return False
    delta = (other.at - one.at).total_seconds()
    return 0.0 <= delta <= window


def coalesced_event_ids(observations: Sequence[InputObservation]) -> tuple[str, ...]:
    """The event ids that collapse into a kept earlier observation, in input order.

    The first observation of a run is kept; every later one that ``may_coalesce`` into a kept
    observation is reported as collapsed.
    """
    kept: list[InputObservation] = []
    collapsed: list[str] = []
    for observation in observations:
        if any(may_coalesce(kept_one, observation) for kept_one in kept):
            collapsed.append(observation.event_id)
        else:
            kept.append(observation)
    return tuple(collapsed)


def claim_verdict(
    claim: Claim,
    *,
    binding: ExecutionBinding | None,
    task_epoch: int,
) -> ClaimVerdict:
    """Judge an owner's claim against the current execution binding.

    A ``SUPERSEDED`` verdict means only that the claim is not the current authority: it is still
    recorded against the ORIGINAL attempt and control. Blanket stale-owner rejection is forbidden,
    so the caller must not drop a superseded claim.
    """
    if binding is None:
        return ClaimVerdict.UNVERIFIED
    if claim.dispatch_id != binding.dispatch_id or claim.attempt_id != binding.attempt_id:
        return ClaimVerdict.SUPERSEDED
    if claim.owner_epoch != task_epoch:
        return ClaimVerdict.SUPERSEDED
    if claim.status_sequence <= binding.status_sequence:
        return ClaimVerdict.STALE_SEQUENCE
    return ClaimVerdict.ACCEPTED


def liveness_window(liveness_at: datetime) -> Liveness:
    """The compaction and suspicion deadlines that follow one liveness signal."""
    return Liveness(
        compact_due_at=liveness_at + timedelta(seconds=LIVENESS_COMPACT_SECONDS),
        suspect_at=liveness_at + timedelta(seconds=SUSPECT_AFTER_SECONDS),
    )


def stop_progress(
    stop_requested_at: datetime,
    *,
    now: datetime,
    inspects: int,
) -> StopProgress:
    """How far to pursue a stop that has not been confirmed.

    ``GIVE_UP`` states that the stop was never confirmed; it must never be reported as a confirmed
    stop.
    """
    deadline = stop_requested_at + timedelta(seconds=STOP_CONFIRM_SECONDS)
    if now < deadline:
        return StopProgress(StopAction.WAIT, inspects, "inside the confirmation window")
    if inspects >= MAX_INSPECTS:
        return StopProgress(StopAction.GIVE_UP, inspects, "inspections exhausted, never a stop")
    if now >= deadline + timedelta(seconds=inspects * INSPECT_INTERVAL_SECONDS):
        return StopProgress(StopAction.INSPECT, inspects, "an inspection is due")
    return StopProgress(StopAction.WAIT, inspects, "waiting for the next inspection slot")
