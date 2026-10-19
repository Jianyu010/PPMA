"""Confidence calibration: map a raw source confidence to a calibrated probability (ADR-0006).

Applied to every outgoing command before it is emitted; a raw (``calibrated=False``) number never
reaches an app (AGENTS.md invariant 10, docs/contract.md §6).

The ``phase`` says what the command was decided on (#405 §4): ``normal`` for a wake over the
space as it stands, ``fast`` for an early wake that ran on a gate verdict before the event's
content was read. A calibrator may give each phase its own prior, because the two are not the
same evidence — that is a property of the sample, not of the command, which is why it is a
parameter of the call and never something a source may set for itself.
"""

from collections.abc import Mapping
from typing import Protocol

from ppma.core.decisions import CommandDraft

NORMAL = "normal"
"""A command decided on the space as it stands: anything read, anything bound, anything issued."""

FAST = "fast"
"""A command decided on a gate verdict alone, before extract and jurisdiction ran (#405)."""

PHASES = (NORMAL, FAST)


class Calibrator(Protocol):
    """Turns a ``CommandDraft``'s confidence into the emitted, calibrated probability."""

    def calibrate(self, draft: CommandDraft, *, phase: str = NORMAL) -> float: ...


class FixedCalibrator:
    """Return a fixed value per command type, else a single default; per phase where set.

    An already-calibrated draft passes through unchanged; an uncalibrated draft gets a fixed
    value so its raw self-reported number is never emitted. Every configured value must lie in
    [0, 1] (docs/contract.md §6). Early wakes always use the explicit ``fast`` prior (default
    0.25), even if a draft claims calibration. Normal-phase behavior stays unchanged.
    """

    def __init__(
        self,
        default: float = 0.5,
        per_type: Mapping[str, float] | None = None,
        *,
        fast: float = 0.25,
    ) -> None:
        for value in (default, fast, *(per_type or {}).values()):
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError(f"calibration value must be in [0, 1]: {value}")
        self._default = default
        self._per_type = dict(per_type or {})
        self._fast = fast

    def calibrate(self, draft: CommandDraft, *, phase: str = NORMAL) -> float:
        if phase not in PHASES:
            raise ValueError(f"unknown calibration phase: {phase}")
        if phase == FAST:
            return self._fast
        if draft.calibrated:
            return draft.confidence
        return self._per_type.get(draft.type, self._default)
