"""How long the local leg actually takes, and whether it can answer inside one attempt (#773 B12).

Section 10.3 step 2 filters candidates that capability, the full window, clearance, health or the
deadline rule out *before* the switch decides which of them starts the reply. Health and capability
were already read there; the deadline was not, and the slice a first attempt gets is the owner's
local wait less the reserve (``local_wait`` in ``local_router``, §8.3.3). A local engine whose
answers take longer than that slice can never answer inside one attempt: it would burn the whole
first attempt and only then hand the question to the API, which is the "wait for the bound and only
then consider a backup" behaviour §20 B12 forbids.

So the router measures its own local sends and this module answers one question about them: does the
observed local leg fit inside one attempt's slice? The measurement is the inference itself, start
and end read from the router's clock, which means the first slow sample after a cold start is
included rather than being excluded as a warm-up oddity - a cold start is exactly what the doc lists
as a latency signal (§10.1), and hiding it would make the forecast optimistic in the one case that
hurts most.

Three limits keep the answer honest:

* A window with an age, so a machine that was slow last week stops deciding today even when nothing
  asks the leg any more (#2116). The window alone could not do that: while the filter keeps the
  local leg out, no local send happens, so no sample arrives to age the old ones out, and a leg that
  recovered on its own stayed excluded for the life of the process. Samples older than
  ``SPAN_MAX_AGE_SECONDS`` are therefore not counted at all; when fewer than ``MIN_SPANS`` fresh
  ones remain the filter makes no claim and the leg is tried again. Nothing is persisted; this is
  a running observation of this process, and a restart forgets it.

  A span is the inference, not the queue. ``LocalInferenceSlot`` serializes every local send, so a
  send that waited behind a converse reply is not evidence about this engine: the wait is measured
  where the slot is acquired (``ollama_client``) and reported through :func:`observing` /
  :func:`note_inference`, so a 3 s inference behind 30 s of queueing is recorded as 3 s rather than
  as a 33 s engine. A leg whose client reports no span keeps the whole-send figure the router
  measures, which is the old behaviour and remains honest for an engine with no queue.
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
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ppma.hyper_agent.ports.types import EngineIdentity

SPAN_WINDOW = 32
"""How many recent local sends one process remembers; older ones fall out of the window."""

SPAN_MAX_AGE_SECONDS = 15 * 60.0
"""How long a sample stays evidence: older ones are not counted, so a recovered leg returns (#2116).

Fifteen minutes is longer than any local attempt slice (the owner's 300 s background wait at the
outside) and shorter than the time it takes a swap or a memory-pressure window to pass, which is
the point: the filter has to stop condemning an engine nobody has asked recently, without giving up
on evidence that is still about the engine as it is now.
"""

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

    Every sample carries when it was taken, and a sample older than ``SPAN_MAX_AGE_SECONDS`` is not
    counted by :meth:`over_slice`` (#2116): while the filter keeps the local leg out no new sample
    arrives, so without an age the window could never notice that the engine recovered. A record
    made without a clock keeps no time and is therefore always counted, which is what a caller that
    does not age its window asked for.
    """

    def __init__(
        self,
        window: int = SPAN_WINDOW,
        *,
        identity: EngineIdentity | None = None,
        build: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if window < 1:
            raise ValueError("the span window holds at least one observation")
        self._window = window
        self._spans: deque[tuple[datetime | None, float]] = deque(maxlen=window)
        self._identity = identity
        self._build = build
        self._clock = clock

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

    def record(self, seconds: float, *, at: datetime | None = None) -> None:
        """Keep one send's duration; a negative value is a clock that moved backwards, not a span.

        A span is what the router measured between two clock reads, so a value below zero means the
        clock is not monotonic. It is dropped rather than recorded, since a negative duration would
        pull the percentile down and make a slow leg look fast. ``at`` is when the sample was taken;
        without it this window's own clock is read, and a window built without one keeps the sample
        untimed (always counted).
        """
        if seconds < 0:
            return
        if at is None and self._clock is not None:
            at = self._clock()
        self._spans.append((at, seconds))

    def values(self) -> tuple[float, ...]:
        """The spans still in the window, oldest first."""
        return tuple(seconds for _, seconds in self._spans)

    def fresh(
        self, now: datetime | None = None, *, max_age: float = SPAN_MAX_AGE_SECONDS
    ) -> tuple[float, ...]:
        """The spans young enough to still be evidence about the engine as it is now (#2116).

        A sample with no time is counted: the caller chose not to age this window, and dropping it
        would make "I did not record when" read as "that send is too old".
        """
        moment = now if now is not None else (self._clock() if self._clock is not None else None)
        if moment is None:
            return self.values()
        limit = timedelta(seconds=max_age)
        return tuple(
            seconds for taken, seconds in self._spans if taken is None or moment - taken <= limit
        )

    def __len__(self) -> int:
        return len(self._spans)

    def over_slice(
        self,
        ceiling: float,
        *,
        now: datetime | None = None,
        max_age: float = SPAN_MAX_AGE_SECONDS,
        minimum: int = MIN_SPANS,
    ) -> bool:
        """``over_slice`` over this window's fresh samples, so a caller need not pass values in."""
        return over_slice(self.fresh(now, max_age=max_age), ceiling, minimum=minimum)


@dataclass(slots=True)
class LocalSpanScope:
    """The window a local send in flight reports its own inference time to (#2116).

    The router opens one around an interactive local ask and the local client notes the inference
    it measured inside it. ``reported`` counts the figures the client produced, so a caller can
    tell whether *this* send was measured or only an earlier one was: a local ask that failed once
    and answered on its retry has two sends, and each is timed on its own (#2125).
    """

    spans: LocalSpans
    reported: int = field(default=0)

    @property
    def recorded(self) -> bool:
        """Whether the client reported any figure inside this scope at all."""
        return self.reported > 0


_SPAN_SCOPE: ContextVar[LocalSpanScope | None] = ContextVar("ppma_local_span_scope", default=None)


@contextmanager
def observing(spans: LocalSpans) -> Iterator[LocalSpanScope]:
    """Open a span scope for one local ask: the client's own inference time wins over the send."""
    scope = LocalSpanScope(spans)
    token = _SPAN_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _SPAN_SCOPE.reset(token)


def note_inference(seconds: float) -> bool:
    """Record one send's inference time if a span scope is open; ``False`` when none is.

    Called by the local client with the time between acquiring the inference slot and the response
    finishing, so queueing behind another send is not charged to the engine. It is a no-op outside
    a span scope, which is every call the router does not time (a background ask, a direct client
    call in a test).
    """
    scope = _SPAN_SCOPE.get()
    if scope is None:
        return False
    scope.spans.record(seconds)
    scope.reported += 1
    return True


@contextmanager
def timed_send(spans: LocalSpans, clock: Callable[[], datetime]) -> Iterator[None]:
    """Time one local send, unless the client reported this send's inference itself (#2116).

    Opened around a single attempt, not the whole retry sequence (#2125): an ask that failed once
    and answered on the retry made two sends of real duration, and recording their sum as one span
    would describe an engine that takes twice as long as it does. With no span scope open - a
    background ask, a direct call - nothing is recorded at all.
    """
    scope = _SPAN_SCOPE.get()
    if scope is None:
        yield
        return
    before = scope.reported
    started = clock()
    try:
        yield
    finally:
        if scope.reported == before:
            spans.record((clock() - started).total_seconds())
