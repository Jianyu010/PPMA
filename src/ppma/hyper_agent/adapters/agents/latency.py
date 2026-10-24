"""How long the local leg actually takes, and whether it can answer inside one attempt (#773 B12).

Section 10.3 step 2 filters candidates that capability, the full window, clearance, health or the
deadline rule out *before* the dial decides which of them starts the reply. Health and capability
were already read there; the deadline was not, and the slice a first attempt gets is a constant
(``FIRST_SLICE_SECONDS``). A local engine whose answers take longer than that constant can never
answer inside one attempt: it would burn the whole first slice and only then hand the question to
the API, which is the "wait for the bound and only then consider a backup" behaviour §20 B12
forbids.

So the router measures its own local sends and this module answers one question about them: does the
observed local leg fit inside one attempt's slice? The measurement is the foreground send itself,
start and end read from the router's clock, which means the first slow sample after a cold start is
included rather than being excluded as a warm-up oddity - a cold start is exactly what the doc lists
as a latency signal (§10.1), and hiding it would make the forecast optimistic in the one case that
hurts most.

Two limits keep the answer honest:

* A window, so a machine that was slow last week stops deciding today. Nothing is persisted; this is
  a running observation of this process, and a restart forgets it.
* A minimum sample count. One slow answer, or one timeout during a model swap, is not evidence about
  the engine, so below ``MIN_SPANS`` the filter makes no claim at all and the dial's order stands.

The comparison is strict: a p95 exactly at the slice fits, because an answer that arrives on the
boundary still arrives. What this cannot see is memory pressure, which has no signal in this build
(no RAM or swap reading exists), and it does not model the API leg at all - that leg's own slice is
not observed here.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence

SPAN_WINDOW = 32
"""How many recent local sends one process remembers; older ones fall out of the window."""

MIN_SPANS = 5
"""Below this many observations the filter claims nothing, so one slow answer condemns nothing."""

P95_FRACTION = 0.95
"""The tail this build compares against the slice (§10.1 lists p95 as a latency signal)."""


def percentile(spans: Sequence[float], fraction: float) -> float | None:
    """The nearest-rank percentile of ``spans``: no interpolation, ``None`` when there are none.

    Nearest rank is chosen over an interpolated one because every value in the answer should be a
    duration that was actually measured. An interpolated p95 of five samples is a number no send
    ever took, and this module exists to report sends.
    """
    if not spans:
        return None
    ordered = sorted(spans)
    rank = max(1, _ceil(len(ordered) * fraction))
    return ordered[min(rank, len(ordered)) - 1]


def p95(spans: Sequence[float]) -> float | None:
    """The nearest-rank 95th percentile of the observed local spans."""
    return percentile(spans, P95_FRACTION)


def _ceil(value: float) -> int:
    """``math.ceil`` without the float-to-int surprise for exact integers."""
    whole = int(value)
    return whole if whole == value else whole + 1


def over_slice(spans: Iterable[float], ceiling: float, *, minimum: int = MIN_SPANS) -> bool:
    """Whether the observed local leg cannot answer inside one attempt's ``ceiling`` seconds.

    ``False`` is the answer whenever this build knows too little to say otherwise: no observations,
    fewer than ``minimum`` of them, or a p95 that fits. That direction matters - a fresh install has
    measured nothing, and a filter that treated "unknown" as "too slow" would take the local model
    away from exactly the owner who just attached it.
    """
    values = tuple(spans)
    if len(values) < max(minimum, 1):
        return False
    observed = p95(values)
    return observed is not None and observed > ceiling


class LocalSpans:
    """A bounded, in-memory record of how long this process's local sends took."""

    def __init__(self, window: int = SPAN_WINDOW) -> None:
        if window < 1:
            raise ValueError("the span window holds at least one observation")
        self._window = window
        self._spans: deque[float] = deque(maxlen=window)

    def record(self, seconds: float) -> None:
        """Keep one send's duration; a negative value is a clock that moved backwards, not a span.

        A span is what the router measured between two clock reads, so a value below zero means the
        clock is not monotonic. It is dropped rather than recorded, since a negative duration would
        pull the percentile down and make a slow leg look fast.
        """
        if seconds < 0:
            return
        self._spans.append(seconds)

    def values(self) -> tuple[float, ...]:
        """The spans still in the window, oldest first."""
        return tuple(self._spans)

    def __len__(self) -> int:
        return len(self._spans)

    def over_slice(self, ceiling: float, *, minimum: int = MIN_SPANS) -> bool:
        """``over_slice`` over this window, so a caller need not pass the values through."""
        return over_slice(self._spans, ceiling, minimum=minimum)
