"""Confidence calibration: map a raw source confidence to a calibrated probability (ADR-0006).

Applied to every outgoing command before it is emitted; a raw (``calibrated=False``) number never
reaches an app (AGENTS.md invariant 10, docs/contract.md §6).
"""

from collections.abc import Mapping
from typing import Protocol

from ppma.epistemic.decisions import CommandDraft


class Calibrator(Protocol):
    """Turns a ``CommandDraft``'s confidence into the emitted, calibrated probability."""

    def calibrate(self, draft: CommandDraft) -> float: ...


class FixedCalibrator:
    """Return a fixed value per command type, else a single default.

    An already-calibrated draft passes through unchanged; an uncalibrated draft gets a fixed
    value so its raw self-reported number is never emitted. Every configured value must lie in
    [0, 1] (docs/contract.md §6).
    """

    def __init__(self, default: float = 0.5, per_type: Mapping[str, float] | None = None) -> None:
        values = {"__default__": default, **(per_type or {})}
        for value in values.values():
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"calibration value must be in [0, 1]: {value}")
        self._default = default
        self._per_type = dict(per_type or {})

    def calibrate(self, draft: CommandDraft) -> float:
        if draft.calibrated:
            return draft.confidence
        return self._per_type.get(draft.type, self._default)
