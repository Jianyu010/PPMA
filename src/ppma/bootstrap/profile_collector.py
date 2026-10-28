"""Collection behind the internal profiler: bounded span trees and atomic usage atoms (#1530).

:class:`ProfileCollector` implements the ``Profiler`` port. It turns one enabled execution into a
tree of spans and atomic usage observations and hands each finished record to the non-blocking
:class:`~ppma.bootstrap.profile_writer.ProfileWriter`. It is per app instance — no module-global
state — so a fake app in a test never shares a trace, a generation or a file with the real one.

Off is the fast path and must stay that way: every entry point checks one boolean first and
returns the shared no-op scope, so a disabled profiler reads no clock, makes no id, touches no
ContextVar, builds no dict and queues nothing. A failure inside collection is counted and logged
and never raised into the caller's business path; ``__exit__`` always returns ``False`` and
``CancelledError`` keeps propagating.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextvars import Token
from types import TracebackType
from typing import Final, Literal

from ppma.bootstrap.profile_records import (
    UsageTally,
    dropped_summary,
    duration_ms,
    model_usage,
    profiling_state,
    span_end,
    status_of,
    trace_start,
    trace_summary,
    utc_now,
)
from ppma.bootstrap.profile_writer import ProfileWriter
from ppma.common.profiling import (
    NULL_SCOPE,
    SPAN_NAMES,
    Component,
    Profiler,
    ProfileScope,
    QueueHandle,
    TraceLink,
    TraceScope,
    UsageObservation,
)
from ppma.common.trace import PROFILE_CONTEXT, ActiveProfile
from ppma_contracts.ids import new_ulid

__all__ = [
    "FAULT_SUMMARY_SECONDS",
    "MAX_ACTIVE_TRACES",
    "MAX_SPANS_PER_TRACE",
    "ProfileCollector",
]

MAX_ACTIVE_TRACES: Final = 128
"""At most this many traces are live at once; more are dropped with a counted, visible reason."""

MAX_SPANS_PER_TRACE: Final = 512
"""At most this many spans one trace may hold; past it the trace is truncated, not unbounded."""

FAULT_SUMMARY_SECONDS: Final = 60.0
"""One ordinary-log fault line per category per minute, so a broken disk cannot flood stderr."""


class _SpanState:
    """One live span: where it hangs, when it started, and the usage attributed to it."""

    __slots__ = ("from_children", "own", "parent_span_id", "started_ns")

    def __init__(self, *, parent_span_id: str | None, started_ns: int) -> None:
        self.parent_span_id = parent_span_id
        self.started_ns = started_ns
        self.own = UsageTally()
        self.from_children = UsageTally()


class _TraceState:
    """One live finite execution root; its totals come only from the atoms recorded under it."""

    __slots__ = (
        "dropped",
        "generation",
        "recorded",
        "root_span_id",
        "spans",
        "started_ns",
        "trace_id",
        "truncated",
        "usage",
    )

    def __init__(
        self, *, trace_id: str, root_span_id: str, generation: int, started_ns: int
    ) -> None:
        self.trace_id = trace_id
        self.root_span_id = root_span_id
        self.generation = generation
        self.started_ns = started_ns
        self.usage = UsageTally()
        self.spans: dict[str, _SpanState] = {}
        self.recorded = 0
        self.truncated = False
        self.dropped = 0  # records this trace lost: a refused write or a bound it hit


class ProfileCollector:
    """Collects spans and usage atoms for one app; thread-safe and always bounded."""

    def __init__(
        self,
        *,
        run_id: str,
        new_id: Callable[[], str] = new_ulid,
        now: Callable[[], int] = time.perf_counter_ns,
        active_traces: int = MAX_ACTIVE_TRACES,
        spans_per_trace: int = MAX_SPANS_PER_TRACE,
        logger: logging.Logger | None = None,
    ) -> None:
        self._run_id = run_id
        self._new_id = new_id
        self._now = now
        self._active_traces = active_traces
        self._spans_per_trace = spans_per_trace
        self._logger = logger or logging.getLogger("ppma.profiling")
        self._lock = threading.Lock()
        self._enabled = False
        self._generation = 0
        self._writer: ProfileWriter | None = None
        self._traces: dict[str, _TraceState] = {}
        self._dropped = 0
        self._dropped_traces = 0
        self._faults: dict[str, float] = {}

    # ------------------------------------------------------------------ control (host only)

    @property
    def profiler(self) -> Profiler:
        """The port object the composition root injects into components."""
        return self

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def dropped_records(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def active_traces(self) -> int:
        with self._lock:
            return len(self._traces)

    def set_writer(self, writer: ProfileWriter | None) -> None:
        self._writer = writer

    def set_enabled(self, enabled: bool) -> int:
        """Publish a new generation; disabling closes open traces as stopped, not as finished."""
        with self._lock:
            self._generation += 1
            self._enabled = bool(enabled)
            generation = self._generation
        if not enabled:
            self.close_all(status="profiling_stopped")
        return generation

    def note_state(
        self,
        state: str,
        *,
        enabled_requested: bool,
        enabled_effective: bool,
        settings_revision: int,
        error_code: str | None = None,
    ) -> None:
        """Record one switch or writer transition, so a reader can tell a gap from a quiet run."""
        self._emit(
            profiling_state(
                run_id=self._run_id,
                at=utc_now(),
                enabled_requested=enabled_requested,
                enabled_effective=enabled_effective,
                state=state,
                settings_revision=settings_revision,
                generation=self._generation,
                dropped_records=self.dropped_records,
                error_code=error_code,
            ),
            trace_id=None,
        )

    def close_all(self, *, status: str) -> None:
        """Close every open root as incomplete: used when collection stops or the app shuts down."""
        with self._lock:
            traces = list(self._traces.values())
            self._traces.clear()
        for trace in traces:
            self._write_summary(trace, status=status, partial=True, ended_ns=self._now())

    def note_dropped(self, reason: str) -> None:
        """A last, bounded account of what the collector had to drop."""
        with self._lock:
            dropped, traces = self._dropped, self._dropped_traces
        if not dropped and not traces:
            return
        self._emit(
            dropped_summary(
                run_id=self._run_id,
                at=utc_now(),
                dropped_records=dropped,
                dropped_traces=traces,
                reason=reason,
            ),
            trace_id=None,
        )

    # ------------------------------------------------------------------ the Profiler port

    @property
    def enabled(self) -> bool:
        return self._enabled

    def trace(
        self,
        kind: str,
        *,
        trigger_token: str | None = None,
        trigger_kind: str | None = None,
        cause_count: int | None = None,
        linked: TraceLink | None = None,
        recovered: bool = False,
    ) -> TraceScope:
        if not self._enabled:
            return _NULL_TRACE
        context = PROFILE_CONTEXT.get()
        if context is not None:
            with self._lock:
                live = context.trace_id in self._traces
            if live:
                # Already inside a collected trace: never open a second root for the same work.
                return _NestedTrace(self.capture())
        return _RootTrace(
            self,
            kind=kind,
            trigger_token=trigger_token,
            trigger_kind=trigger_kind,
            cause_count=cause_count,
            linked=linked,
            recovered=recovered,
        )

    def span(self, name: str, *, component: Component, attempt: int | None = None) -> ProfileScope:
        if not self._enabled:
            return NULL_SCOPE
        if name not in SPAN_NAMES:
            self._fault("unknown_span_name")
            return NULL_SCOPE
        context = PROFILE_CONTEXT.get()
        if context is None:
            return NULL_SCOPE
        started_ns = self._now()
        with self._lock:
            trace = self._traces.get(context.trace_id)
            if trace is None:
                return NULL_SCOPE
            if trace.recorded >= self._spans_per_trace:
                # Truncation is this trace's loss too: its summary must name the count.
                trace.truncated = True
                trace.dropped += 1
                self._dropped += 1
                return NULL_SCOPE
            span_id = self._new_id()
            trace.spans[span_id] = _SpanState(parent_span_id=context.span_id, started_ns=started_ns)
            trace.recorded += 1
        token: Token[ActiveProfile | None] = PROFILE_CONTEXT.set(
            ActiveProfile(
                trace_id=context.trace_id,
                span_id=span_id,
                parent_span_id=context.span_id,
                trigger_token=context.trigger_token,
            )
        )
        return _SpanScope(
            self,
            token=token,
            trace_id=context.trace_id,
            span_id=span_id,
            component=component,
            name=name,
            started_ns=started_ns,
            attempt=attempt,
        )

    def capture(self) -> TraceLink | None:
        if not self._enabled:
            return None
        context = PROFILE_CONTEXT.get()
        if context is None:
            return None
        return TraceLink(
            trace_id=context.trace_id,
            span_id=context.span_id,
            trigger_token=context.trigger_token,
        )

    def attach(self, link: TraceLink | None) -> ProfileScope:
        if not self._enabled or link is None:
            return NULL_SCOPE
        with self._lock:
            trace = self._traces.get(link.trace_id)
            if trace is None:
                return NULL_SCOPE
            span_id = link.span_id if link.span_id in trace.spans else trace.root_span_id
        token: Token[ActiveProfile | None] = PROFILE_CONTEXT.set(
            ActiveProfile(
                trace_id=trace.trace_id,
                span_id=span_id,
                trigger_token=link.trigger_token,
            )
        )
        return _PlainScope(token)

    def enqueue(self) -> QueueHandle | None:
        if not self._enabled:
            return None
        context = PROFILE_CONTEXT.get()
        if context is None:
            return None
        return QueueHandle(
            link=TraceLink(
                trace_id=context.trace_id,
                span_id=context.span_id,
                trigger_token=context.trigger_token,
            ),
            enqueued_ns=self._now(),
            generation=self._generation,
        )

    def adopt(self, handle: QueueHandle | None) -> ProfileScope:
        if not self._enabled or handle is None:
            return NULL_SCOPE
        if handle.generation != self._generation:
            # Enqueued under a previous generation: its trace was stopped, so it stays stopped.
            return NULL_SCOPE
        ended_ns = self._now()
        link = handle.link
        with self._lock:
            trace = self._traces.get(link.trace_id)
            if trace is None:
                return NULL_SCOPE
            parent_span_id = link.span_id if link.span_id in trace.spans else trace.root_span_id
            if trace.recorded >= self._spans_per_trace:
                # Truncation is this trace's loss too: its summary must name the count.
                trace.truncated = True
                trace.dropped += 1
                self._dropped += 1
                return NULL_SCOPE
            trace.recorded += 1
            elapsed = duration_ms(min(handle.enqueued_ns, ended_ns), ended_ns)
            queue_record = span_end(
                run_id=self._run_id,
                trace_id=trace.trace_id,
                span_id=self._new_id(),
                parent_span_id=parent_span_id,
                component=Component.RUNTIME,
                name="runtime.queue_wait",
                at=utc_now(),
                elapsed_ms=elapsed,
                status="ok",
                usage=UsageTally(),
            )
        self._emit(queue_record, trace_id=link.trace_id)
        token: Token[ActiveProfile | None] = PROFILE_CONTEXT.set(
            ActiveProfile(
                trace_id=trace.trace_id,
                span_id=parent_span_id,
                trigger_token=link.trigger_token,
            )
        )
        return _PlainScope(token)

    def observe_usage(self, observation: UsageObservation) -> None:
        if not self._enabled:
            return
        context = PROFILE_CONTEXT.get()
        if context is None:
            return
        with self._lock:
            trace = self._traces.get(context.trace_id)
            if trace is None:
                self._dropped += 1
                return
            trace.usage.add(observation)
            span = trace.spans.get(context.span_id) if context.span_id else None
            if span is not None:
                span.own.add(observation)
            usage_id = self._new_id()
        self._emit(
            model_usage(
                run_id=self._run_id,
                trace_id=trace.trace_id,
                span_id=context.span_id,
                usage_id=usage_id,
                at=utc_now(),
                observation=observation,
            ),
            trace_id=trace.trace_id,
        )

    # ------------------------------------------------------------------ span and root lifecycle

    def _begin_root(
        self,
        *,
        kind: str,
        trigger_token: str | None,
        trigger_kind: str | None,
        cause_count: int | None,
        linked: TraceLink | None,
        recovered: bool,
    ) -> tuple[str, str] | None:
        started_ns = self._now()
        with self._lock:
            if not self._enabled:
                return None
            if len(self._traces) >= self._active_traces:
                self._dropped_traces += 1
                self._dropped += 1
                return None
            trace_id = self._new_id()
            root_span_id = self._new_id()
            generation = self._generation
            self._traces[trace_id] = _TraceState(
                trace_id=trace_id,
                root_span_id=root_span_id,
                generation=generation,
                started_ns=started_ns,
            )
        self._emit(
            trace_start(
                run_id=self._run_id,
                trace_id=trace_id,
                span_id=root_span_id,
                kind=kind,
                at=utc_now(),
                generation=generation,
                trigger_token=trigger_token,
                trigger_kind=trigger_kind,
                cause_count=cause_count,
                linked_trace_id=linked.trace_id if linked else None,
                linked_span_id=linked.span_id if linked else None,
                recovered=recovered,
            ),
            trace_id=trace_id,
        )
        return trace_id, root_span_id

    def _end_root(self, trace_id: str, error_kind: type[BaseException] | None) -> None:
        ended_ns = self._now()
        with self._lock:
            trace = self._traces.pop(trace_id, None)
        if trace is None:
            return
        status, _ = status_of(error_kind)
        self._write_summary(trace, status=status, partial=False, ended_ns=ended_ns)

    def _write_summary(
        self, trace: _TraceState, *, status: str, partial: bool, ended_ns: int
    ) -> None:
        incomplete = partial or trace.truncated or trace.dropped > 0
        self._emit(
            trace_summary(
                run_id=self._run_id,
                trace_id=trace.trace_id,
                at=utc_now(),
                elapsed_ms=duration_ms(trace.started_ns, ended_ns),
                status=status,
                usage=trace.usage,
                spans=trace.recorded,
                partial=incomplete or not trace.usage.complete,
                dropped_records=trace.dropped,
            ),
            trace_id=trace.trace_id,
        )

    def _end_span(
        self,
        *,
        trace_id: str,
        span_id: str,
        name: str,
        component: Component,
        started_ns: int,
        attempt: int | None,
        error_kind: type[BaseException] | None,
    ) -> None:
        ended_ns = self._now()
        status, error_class = status_of(error_kind)
        with self._lock:
            trace = self._traces.get(trace_id)
            if trace is None:
                return
            state = trace.spans.pop(span_id, None)
            if state is None:
                return
            rollup = UsageTally()
            rollup.merge(state.own)
            rollup.merge(state.from_children)
            parent = trace.spans.get(state.parent_span_id) if state.parent_span_id else None
            if parent is not None:
                parent.from_children.merge(rollup)
            truncated = trace.truncated
        self._emit(
            span_end(
                run_id=self._run_id,
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=state.parent_span_id,
                component=component,
                name=name,
                at=utc_now(),
                elapsed_ms=duration_ms(started_ns, ended_ns),
                status=status,
                usage=rollup,
                attempt=attempt,
                error_class=error_class,
                truncated=truncated,
            ),
            trace_id=trace_id,
        )

    # ------------------------------------------------------------------ emitting

    def _emit(self, record: dict[str, object], *, trace_id: str | None) -> None:
        writer = self._writer
        if writer is None:
            with self._lock:
                self._dropped += 1
            return
        if writer.submit(record):
            return
        if trace_id is None:
            return
        with self._lock:
            trace = self._traces.get(trace_id)
            if trace is not None:
                trace.dropped += 1

    def _fault(self, code: str) -> None:
        """One ordinary-log line per category per minute; never the same flood every record."""
        now = time.monotonic()
        with self._lock:
            last = self._faults.get(code)
            if last is not None and now - last < FAULT_SUMMARY_SECONDS:
                return
            if len(self._faults) >= 16:
                self._faults.clear()
            self._faults[code] = now
        self._logger.warning("profiling diagnostics incomplete: %s", code)


class _RootTrace:
    """One finite execution root: registers on entry, writes its summary on exit."""

    __slots__ = (
        "_cause_count",
        "_collector",
        "_kind",
        "_link",
        "_linked",
        "_recovered",
        "_token",
        "_trace_id",
        "_trigger_kind",
        "_trigger_token",
    )

    def __init__(
        self,
        collector: ProfileCollector,
        *,
        kind: str,
        trigger_token: str | None,
        trigger_kind: str | None,
        cause_count: int | None,
        linked: TraceLink | None,
        recovered: bool,
    ) -> None:
        self._collector = collector
        self._kind = kind
        self._trigger_token = trigger_token
        self._trigger_kind = trigger_kind
        self._cause_count = cause_count
        self._linked = linked
        self._recovered = recovered
        self._token: Token[ActiveProfile | None] | None = None
        self._trace_id: str | None = None
        self._link: TraceLink | None = None

    @property
    def link(self) -> TraceLink | None:
        return self._link

    def __enter__(self) -> TraceScope:
        try:
            begun = self._collector._begin_root(
                kind=self._kind,
                trigger_token=self._trigger_token,
                trigger_kind=self._trigger_kind,
                cause_count=self._cause_count,
                linked=self._linked,
                recovered=self._recovered,
            )
            if begun is None:
                return self
            trace_id, root_span_id = begun
            self._trace_id = trace_id
            self._token = PROFILE_CONTEXT.set(
                ActiveProfile(
                    trace_id=trace_id,
                    span_id=root_span_id,
                    trigger_token=self._trigger_token,
                )
            )
            self._link = TraceLink(
                trace_id=trace_id,
                span_id=root_span_id,
                trigger_token=self._trigger_token,
            )
        except Exception:  # diagnostics must never break the business path
            self._collector._fault("trace_start_failed")
            self._token = None
            self._trace_id = None
            self._link = None
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        token, self._token = self._token, None
        if token is not None:
            _reset(token)
        trace_id, self._trace_id = self._trace_id, None
        if trace_id is not None:
            try:
                self._collector._end_root(trace_id, kind)
            except Exception:
                self._collector._fault("trace_end_failed")
        return False


class _NestedTrace:
    """A ``trace()`` inside a live trace: it joins the outer one instead of opening a root."""

    __slots__ = ("_link",)

    def __init__(self, link: TraceLink | None) -> None:
        self._link = link

    @property
    def link(self) -> TraceLink | None:
        return self._link

    def __enter__(self) -> TraceScope:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        return False


class _SpanScope:
    """One timed stage; its ``__exit__`` always returns ``False`` and never raises."""

    __slots__ = (
        "_attempt",
        "_collector",
        "_component",
        "_name",
        "_span_id",
        "_started_ns",
        "_token",
        "_trace_id",
    )

    def __init__(
        self,
        collector: ProfileCollector,
        *,
        token: Token[ActiveProfile | None],
        trace_id: str,
        span_id: str,
        component: Component,
        name: str,
        started_ns: int,
        attempt: int | None,
    ) -> None:
        self._collector = collector
        self._token = token
        self._trace_id = trace_id
        self._span_id = span_id
        self._component = component
        self._name = name
        self._started_ns = started_ns
        self._attempt = attempt

    def __enter__(self) -> ProfileScope:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        _reset(self._token)
        try:
            self._collector._end_span(
                trace_id=self._trace_id,
                span_id=self._span_id,
                name=self._name,
                component=self._component,
                started_ns=self._started_ns,
                attempt=self._attempt,
                error_kind=kind,
            )
        except Exception:
            self._collector._fault("span_end_failed")
        return False


class _PlainScope:
    """Restores a context set by ``attach``/``adopt``; records nothing of its own."""

    __slots__ = ("_token",)

    def __init__(self, token: Token[ActiveProfile | None]) -> None:
        self._token = token

    def __enter__(self) -> ProfileScope:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        _reset(self._token)
        return False


class _NullTraceScope:
    """The disabled profiler's root: no link, no work."""

    __slots__ = ()

    @property
    def link(self) -> TraceLink | None:
        return None

    def __enter__(self) -> TraceScope:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        return False


_NULL_TRACE = _NullTraceScope()


def _reset(token: Token[ActiveProfile | None]) -> None:
    """Restore the previous diagnostic context; a reset in another task is simply dropped."""
    try:
        PROFILE_CONTEXT.reset(token)
    except (ValueError, RuntimeError):
        return
