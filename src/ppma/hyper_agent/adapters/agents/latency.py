"""How long the local leg actually takes, and whether it can answer inside one attempt (#773 B12).

Section 10.3 step 2 filters candidates that capability, the full window, clearance, health or the
deadline rule out *before* the switch decides which of them starts the reply. Health and capability
were already read there; the deadline was not, and the slice a first attempt gets is the owner's
local wait less the reserve (``local_wait`` in ``local_router``, §8.3.3). A local engine whose
answers take longer than that slice can never answer inside one attempt: it would burn the whole
first attempt and only then hand the question to the API, which is the "wait for the bound and only
then consider a backup" behaviour §20 B12 forbids.

So the router measures its own local sends and this module answers one question about them: does the
observed local leg fit inside one attempt's slice? The measurement is the foreground send itself,
start and end read from the router's clock, which means the first slow sample after a cold start is
included rather than being excluded as a warm-up oddity - a cold start is exactly what the doc lists
as a latency signal (§10.1), and hiding it would make the forecast optimistic in the one case that
hurts most.

Three limits keep the answer honest:

* A window, so a machine that was slow last week stops deciding today - for as long as the window
  keeps being fed. Nothing is persisted; this is a running observation of this process, and a
  restart forgets it. Note what the window cannot do on its own: while the filter is keeping the
  local leg out, no local send happens, so no sample arrives to age the old ones out. The window is
  what makes a *recovering* leg visible again once something asks it, not a clock that expires.
* One engine. A span is a measurement of one model on one build, so the window carries the
  :class:`EngineIdentity` and runtime build its samples were taken on and starts empty when either
  changes (§20 E04: what was measured about one model is never inherited by another, and the case
  lists runtime beside model and quantization). Without this the p95 of a slow model went on
  filtering the fast one that replaced it — the same mistake §18.3 refused for pairs, made in the
  one place that had no identity to check.
* A minimum sample count. One slow answer, or one timeout during a model swap, is not evidence about
  the engine, so below ``MIN_SPANS`` the filter makes no claim at all and the switch's order stands.

The comparison is strict: a p95 exactly at the slice fits, because an answer that arrives on the
boundary still arrives. What this forecast does not use is memory pressure, and since round 100
that is a choice rather than a gap: ``HardwareSnapshot.memory_pressure`` exists, ``hardware`` reads
it at every preflight on both platforms, and ``catalog.withheld`` uses it to narrow what may be
offered while the reading is tight (§20 B12). It is not used here because it answers a different
question - whether a model may be installed on this machine now, rather than how long this engine's
answers take - and because a filter that condemned a leg on weather nobody measured would take the
model away with no send to blame, which is the direction the three limits above exist to keep. So a
tight machine narrows the offer and leaves this forecast alone; what closes the gap between them is
a measured span, which is the only evidence this module accepts. Swap is still unread, and this does
not model the API leg either: that leg's own slice is not observed here.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence

from ppma.hyper_agent.ports.types import EngineIdentity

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
    """A bounded, in-memory record of how long one engine's local sends took.

    The window belongs to an engine, because a duration is evidence about that engine rather than
    about local models in general: both the :class:`EngineIdentity` (provider, model, and the pinned
    digest when this build chose the bytes) and the serving runtime's build, which §20 E04 counts as
    part of the same change. ``identity`` is ``None`` until someone says which engine the samples
    belong to; :meth:`retarget` says so, and empties the window when the answer changes, since
    samples that cannot be attributed to this engine must not decide for it.
    """

    def __init__(
        self,
        window: int = SPAN_WINDOW,
        *,
        identity: EngineIdentity | None = None,
        build: str | None = None,
    ) -> None:
        if window < 1:
            raise ValueError("the span window holds at least one observation")
        self._window = window
        self._spans: deque[float] = deque(maxlen=window)
        self._identity = identity
        self._build = build

    @property
    def identity(self) -> EngineIdentity | None:
        """The engine these samples were measured on, when that is known."""
        return self._identity

    @property
    def build(self) -> str | None:
        """The serving runtime's build these samples were measured under, when known.

        ``None`` is "not known" rather than "unchanged": an attached runtime the owner started
        leaves no build on the record, and an install that later names one is a change, because the
        window cannot show the leg is the same under a build it was never told about.
        """
        return self._build

    def retarget(self, identity: EngineIdentity, build: str | None = None) -> bool:
        """Say which engine the window is about, emptying it when that engine has changed.

        ``build`` is the serving runtime's build, so a runtime upgrade over the same weights empties
        the window too: §20 E04 lists runtime beside model and quantization, and a window left from
        another build would be a measurement of software that is no longer answering. Returns
        whether it was emptied. A window that already holds samples and belongs to no engine is
        emptied as well: a duration nobody can attribute is not evidence about the engine asking
        now, which is the direction that keeps the filter from condemning a model it never measured.
        """
        if self._identity == identity and self._build == build:
            return False
        emptied = bool(self._spans)
        self._spans.clear()
        self._identity = identity
        self._build = build
        return emptied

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
