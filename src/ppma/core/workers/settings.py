"""What a space's Workers may be tuned by (ADR-0041 points 6 and 8)."""

from dataclasses import dataclass

COMPACT_FACTOR = 2.0
"""A transcript is compacted once it passes this many times its base (point 6, measured)."""


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    """The Workers' tunables; the defaults are the ones ADR-0041 measured."""

    compact_factor: float = COMPACT_FACTOR

    def __post_init__(self) -> None:
        if self.compact_factor < 1:
            raise ValueError(f"a compaction factor below 1 compacts every input: {self}")
