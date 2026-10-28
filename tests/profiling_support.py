"""Test doubles for the injected profiling port (#1530): a recorder, not a host.

``RecordingProfiler`` implements the full ``Profiler`` Protocol and keeps what a test needs to
assert on — span names and their components, trace roots, usage atoms, whether collection was on —
without a writer, a thread or a file. It is deliberately a *port* double: the real host
(``ProfileCollector`` behind ``ProfilingController``) is exercised in
``tests/bootstrap/test_profiling.py`` and must not be replaced here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import TracebackType
from typing import Literal

from ppma.common.profiling import (
    Component,
    Profiler,
    ProfileScope,
    QueueHandle,
    TraceLink,
    TraceScope,
    UsageObservation,
)


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """One finished span as the component reported it."""

    name: str
    component: Component
    attempt: int | None = None
    failed: bool = False


@dataclass(frozen=True, slots=True)
class TraceRecord:
    """One root trace, with what it was opened with."""

    kind: str
    trigger_token: str | None = None
    linked: TraceLink | None = None
    adopted: bool = False
    recovered: bool = False
    trigger_kind: str | None = None
    cause_count: int | None = None


@dataclass
class RecordingProfiler(Profiler):
    """A ``Profiler`` that records calls in memory; the sink a component test asserts on."""

    on: bool = True
    spans: list[SpanRecord] = field(default_factory=list)
    traces: list[TraceRecord] = field(default_factory=list)
    usage: list[UsageObservation] = field(default_factory=list)
    captures: int = 0
    enqueues: int = 0
    adopts: list[QueueHandle | None] = field(default_factory=list)
    attachments: list[TraceLink | None] = field(default_factory=list)
    #: Everything a caller would have to compute even when collection is off.
    calls_when_off: int = 0

    @property
    def enabled(self) -> bool:
        return self.on

    def _note_off(self) -> None:
        self.calls_when_off += 1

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
        if not self.on:
            self._note_off()
            return _NoopTrace()
        self.traces.append(
            TraceRecord(
                kind=kind,
                trigger_token=trigger_token,
                trigger_kind=trigger_kind,
                cause_count=cause_count,
                linked=linked,
                recovered=recovered,
            )
        )
        return _NoopTrace()

    def span(self, name: str, *, component: Component, attempt: int | None = None) -> ProfileScope:
        if not self.on:
            self._note_off()
            return _NoopScope()
        return _RecordingSpan(self, name=name, component=component, attempt=attempt)

    def capture(self) -> TraceLink | None:
        if not self.on:
            self._note_off()
            return None
        self.captures += 1
        return TraceLink(trace_id="trace", span_id=None, trigger_token=None)

    def attach(self, link: TraceLink | None) -> ProfileScope:
        if not self.on:
            self._note_off()
            return _NoopScope()
        self.attachments.append(link)
        return _NoopScope()

    def enqueue(self) -> QueueHandle | None:
        if not self.on:
            self._note_off()
            return None
        self.enqueues += 1
        return QueueHandle(
            link=TraceLink(trace_id="trace", span_id=None, trigger_token=None),
            enqueued_ns=0,
            generation=0,
        )

    def adopt(self, handle: QueueHandle | None) -> ProfileScope:
        if not self.on:
            self._note_off()
            return _NoopScope()
        self.adopts.append(handle)
        return _NoopScope()

    def observe_usage(self, observation: UsageObservation) -> None:
        if not self.on:
            self._note_off()
            return
        self.usage.append(observation)

    # ---------------------------------------------------------------- convenience for assertions

    @property
    def span_names(self) -> list[str]:
        return [span.name for span in self.spans]

    def names_of(self, component: Component) -> list[str]:
        """Every span name recorded for one component, in order."""
        return [span.name for span in self.spans if span.component is component]


class _NoopScope(ProfileScope):
    """A scope that records nothing; exits ``False`` so it never swallows an exception."""

    def __enter__(self) -> _NoopScope:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        return False


class _RecordingSpan(_NoopScope):
    """One span that appends itself to the recorder when it closes."""

    def __init__(
        self, owner: RecordingProfiler, *, name: str, component: Component, attempt: int | None
    ) -> None:
        self._owner = owner
        self._name = name
        self._component = component
        self._attempt = attempt
        self._failed = False

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        self._owner.spans.append(
            SpanRecord(
                name=self._name,
                component=self._component,
                attempt=self._attempt,
                failed=exc is not None,
            )
        )
        return False


class _NoopTrace(_NoopScope):
    """A root-trace scope whose body is not recorded by this double."""

    @property
    def link(self) -> TraceLink | None:
        return None
