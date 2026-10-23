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
    """The canonical ``MissionInput`` record keys this pass registered."""
    deliveries: tuple[str, ...] = ()
    """The outbox message ids this pass queued, one per live assignment."""
    scans: tuple[str, ...] = ()
    """The route ids whose scan record this pass wrote or advanced."""
