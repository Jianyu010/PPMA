"""What a restart surveyed, and what resuming it recorded (handoff 2026-10-22 §17).

These are Core seam types rather than facade ones, because the Runtime reads them from the
``Core`` it holds: the survey is the committed plan a restart is about to act on, and the
resumption is the single ordered commit that acted on it. Keeping them here lets both the Core
protocol and the facade that implements it name the same shape without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MissionSurvey:
    """What restart must act on, derived only from committed records.

    ``held`` entries are ``"<task id>: <reason>"`` (see
    :data:`ppma.core.facade.mission_recovery.HELD_SEPARATOR`): a task a restart refuses to resume,
    with the recorded reason it refuses, so a status projection can explain the block instead of
    inventing progress.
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
    ended: tuple[str, ...] = ()
    """Task ids this restart ends because their committed lifetime ran out (PPMA#171)."""
    inconsistent: tuple[str, ...] = ()
    """``"<code>: <reason>"`` for every disagreement among linked records (#1518).

    Each entry names the task, what disagrees and what to inspect. A disagreement that may hide a
    live attempt also appears under ``held``: recovery keeps that task's locks and does not end,
    resume or settle it from records that contradict each other."""


@dataclass(frozen=True, slots=True)
class MissionResumption:
    """One startup recovery: the plan that was surveyed and the commit that carried it out.

    ``survey`` is what recovery reported it would act on, and ``version``/``decision_id`` are the
    commit that answered it. ``resume`` re-reads the space before it writes, so what it commits is
    what is true now rather than what was true a moment ago (§17 step 7); when there was nothing
    left to record, ``version`` is the version recovery read and no commit was made.
    """

    survey: MissionSurvey
    version: int
    decision_id: str
