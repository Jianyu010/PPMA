"""What one registration pass recorded (handoff 2026-10-22 §14.1, ADR-0044 §6.3).

A Core seam type rather than a facade one, for the same reason
:mod:`ppma.core.mission_control.survey` is: the Runtime drives the pass from the ``Core`` it
holds, so the Core protocol and the facade that implements it must name the same shape without
importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    """What one registration pass recorded, for a caller's report; it authorizes nothing.

    A version with no inputs and no deliveries means the pass found nothing new: no commit was
    made, so the space did not move.
    """

    version: int = 0
    inputs: tuple[str, ...] = ()
    """The canonical ``MissionInput`` record keys this pass registered or widened."""
    deliveries: tuple[str, ...] = ()
    """The outbox message ids this pass queued, one per live assignment.

    A pending send whose ``required_refs`` this pass widened is included: it is work the sender
    has to look at again, even though the row already existed.
    """
    scans: tuple[str, ...] = ()
    """The route ids whose scan record this pass wrote or advanced."""
    blocked: int = 0
    """Routes with ledger entries this pass could not materialize because the task's open-input
    cap was full (§15).

    Not work the caller may retry: only settling an open input makes room, so a drain that spun on
    this would spin forever. It is reported so a pass that recorded nothing is still distinguishable
    from one that was caught up.
    """
