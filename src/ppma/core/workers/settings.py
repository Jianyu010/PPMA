"""What a space's Workers may be tuned by (ADR-0041 points 6 and 8)."""

import math
from dataclasses import dataclass
from datetime import timedelta

COMPACT_FACTOR = 2.0
"""A transcript is compacted once it passes this many times its base (point 6, measured)."""

COMPACT_FLOOR = 2000
"""The base a compaction threshold is measured from, at least: with a small base a mission's
inputs and reports alone pass 2x and every mission compacts, so the next gets no transcript reuse
(#1010). 2000 tokens stays under a typical mission round (input + report + verdict ~400-500) so a
handful of rounds still accumulate before one compaction."""

IDLE_AFTER = timedelta(days=7)
"""How long without an input before a Worker is archived (point 8, measured: 3 → 7 days halves
revivals, 5.2% → 2.8% of follow-ups; 14 days gains about a point and keeps ~30% more live)."""

CAP = 512
"""The most live Workers a space keeps (point 8; the owner's ledger peaked at 430 under a 7-day
timeout, p95 385, and those are upper bounds)."""


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    """The Workers' tunables; the defaults are the ones ADR-0041 measured."""

    compact_factor: float = COMPACT_FACTOR
    compact_floor: int = COMPACT_FLOOR
    idle_after: timedelta = IDLE_AFTER
    cap: int = CAP

    def __post_init__(self) -> None:
        # ``nan`` and ``inf`` would compare false and never compact (#962 F3).
        if not math.isfinite(self.compact_factor) or self.compact_factor < 1:
            raise ValueError(f"a compaction factor below 1 compacts every input: {self}")
        if self.compact_floor < 0:
            raise ValueError(f"a compaction floor below 0 is not a threshold: {self}")
        if self.idle_after <= timedelta(0):
            raise ValueError(f"an idle timeout must be positive: {self}")
        if self.cap < 1:
            raise ValueError(f"a cap below 1 refuses every Worker: {self}")
