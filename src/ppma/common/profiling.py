"""The injected profiling port (#1530): diagnostic identities, usage observations, no I/O.

PPMA records the key steps of one finite execution (queue wait, Core, Ingestor, Commander,
model calls, Missions stages, result hand-off) as a tree of spans. This module is the part every
component is allowed to depend on: immutable value types, the ``Profiler`` /
``ProfileScope`` / ``ProfilerControl`` Protocols, and the fixed enumerations a record may carry.
It deliberately does no work — no clock reads, no ids, no files, no background tasks, no
configuration — so importing it cannot couple the Core to the host that collects the data.

Two speeds matter here. When profiling is off the injected object must be a no-op that costs one
attribute check: no clock read, no id, no ContextVar, no dict, no queue. A call site should
therefore ask the profiler for a scope and use it, never build expensive attributes first:

```python
with self._profiler.span("commander.decide", component=Component.COMMANDER):
    answer = await asks.json(...)  # the call and its exception semantics are unchanged
```

A profiler never swallows, replaces or wraps a business exception: every scope's ``__exit__``
returns ``False``, and a failure inside the collector is caught where it happens. The data this
port produces is diagnostics only — it is never read back as authorization, deduplication,
scheduling input, budget, calibration or Mission state.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import TracebackType
from typing import Literal, Protocol, runtime_checkable


class Component(StrEnum):
    """The fixed component a span belongs to; never a dynamic task, mission or model id."""

    RUNTIME = "runtime"
    CORE = "core"
    INGESTOR = "ingestor"
    COMMANDER = "commander"
    HYPER_AGENT = "hyper_agent"
    MISSIONS = "missions"
    HOST = "host"
    DISPATCH = "dispatch"
    API = "api"


class UsageMode(StrEnum):
    """Where a usage observation came from (#1530 §8)."""

    LIVE = "live"
    """A real provider call, API or local engine."""

    LOCAL_LIVE = "local_live"
    """A call that ran on a locally hosted model; real tokens, not necessarily a provider bill."""

    REPLAY = "replay"
    """A cassette hit: this run spent nothing; the recorded tokens are listed, never spent."""

    UNKNOWN = "unknown"
    """A call whose origin the host could not name."""


class UsageSource(StrEnum):
    """How the numbers of one usage observation were obtained."""

    PROVIDER = "provider"
    """The provider's own ``usage`` block, read at the real HTTP/transport boundary."""

    ADAPTER_AGGREGATE = "adapter_aggregate"
    """A final ``AskAnswer.usage`` where no lower-level atom is available."""

    EXTERNAL_AGGREGATE = "external_aggregate"
    """A whole-run total an opaque external harness reports; no internal breakdown exists."""


class UsageStatus(StrEnum):
    """Whether the reported numbers can be treated as a complete measurement."""

    REPORTED = "reported"
    """The provider reported the value (an explicit zero is a reported zero)."""

    PARTIAL = "partial"
    """Some fields were reported and some were not."""

    UNKNOWN = "unknown"
    """Nothing was reported; the defaults are not a measurement."""


@dataclass(frozen=True, slots=True)
class TraceLink:
    """A bounded, non-secret pointer to one span of one trace, safe to hand across a task.

    ``trace_id`` identifies one finite execution; ``span_id`` is the span the linked work hangs
    from (``None`` for a trace whose root span already ended). ``trigger_token`` is the existing
    hashed ``TRACE_TOKEN`` value, kept only so an old log line and a new record can be compared.
    """

    trace_id: str
    span_id: str | None = None
    trigger_token: str | None = None


@dataclass(frozen=True, slots=True)
class QueueHandle:
    """What a queue item carries so the worker that dequeues it can restore the trace (#1530 §6).

    A worker task is created long before an item is submitted, so it cannot inherit the
    submitter's context. The handle holds the immutable link plus the monotonic enqueue instant;
    ``Profiler.adopt`` restores the link and records ``runtime.queue_wait`` from that instant.
    """

    link: TraceLink
    enqueued_ns: int
    generation: int


@dataclass(frozen=True, slots=True)
class UsageObservation:
    """One atomic, identifiable model-usage measurement (#1530 §8).

    ``input_tokens`` counts the whole prompt, cache reads and writes included; the cache fields
    are its reported subsets and are never added to a total. ``None`` means the source did not
    report the field — it is not a zero. A ``REPLAY`` observation's tokens were recorded when the
    cassette was written and are not spend of this run.
    """

    mode: UsageMode = UsageMode.LIVE
    source: UsageSource = UsageSource.PROVIDER
    status: UsageStatus = UsageStatus.REPORTED
    engine_kind: str = "unknown"
    role: str = "main"
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    calls: int = 1
    cost_usd: float | None = None
    model_label: str | None = None
    """A bounded, non-secret model identity (a short hash), never an arbitrary display name."""
    engine_internal_breakdown: bool = True
    """``False`` when the source could only offer a whole-run aggregate (opaque harness)."""


@dataclass(frozen=True, slots=True)
class ProfileStatus:
    """What the GUI shows: the request, the effect, and whether the log is actually being written.

    ``enabled_requested`` is the saved preference; ``enabled_effective`` is whether records are
    being collected now. They differ while a writer cannot start or after disk trouble, so the
    UI never shows a bare local boolean as if it were the server's state.
    """

    enabled_requested: bool = False
    enabled_effective: bool = False
    state: str = "off"
    """One of ``off``, ``on``, ``degraded`` or ``error``."""
    settings_revision: int = 0
    dropped_records: int = 0
    last_error_code: str | None = None
    log_path: str | None = None
    active_traces: int = 0


@runtime_checkable
class ProfileScope(Protocol):
    """One timed region of one trace; entering is when its clock starts."""

    def __enter__(self) -> ProfileScope: ...

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]: ...


@runtime_checkable
class TraceScope(ProfileScope, Protocol):
    """The root of one finite execution: ``link`` is available once entered."""

    @property
    def link(self) -> TraceLink | None: ...


@runtime_checkable
class Profiler(Protocol):
    """The diagnostics-only sink every component may hold."""

    @property
    def enabled(self) -> bool:
        """Whether collection is on right now (a cheap check for expensive diagnostics)."""
        ...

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
        """Start one finite root trace; ``linked`` names the cause when this is a new root.

        ``trigger_kind`` is one name from :data:`TRIGGER_KINDS`, and ``cause_count`` is how many
        cause ids a coalesced wake carries — ``0`` when it names none, as on recovery. Both exist
        so a reader can tell what opened a trace without inferring it from the shape of the spans
        (#1839); neither carries an identifier or a user's words, and the count is never the ids
        themselves.
        """
        ...

    def span(self, name: str, *, component: Component, attempt: int | None = None) -> ProfileScope:
        """Time one fixed stage inside the current trace; a no-op outside one."""
        ...

    def capture(self) -> TraceLink | None:
        """The current trace/span as an immutable link, or ``None`` when nothing is collected."""
        ...

    def attach(self, link: TraceLink | None) -> ProfileScope:
        """Run the body with ``link`` as the current parent; nothing is recorded for the body."""
        ...

    def enqueue(self) -> QueueHandle | None:
        """The handle a queue item carries from its submitter to whichever worker takes it."""
        ...

    def adopt(self, handle: QueueHandle | None) -> ProfileScope:
        """Restore a dequeued item's trace and record ``runtime.queue_wait`` from its handle."""
        ...

    def observe_usage(self, observation: UsageObservation) -> None:
        """Record one atomic usage measurement against the span this task is inside."""
        ...


@runtime_checkable
class ProfilerControl(Protocol):
    """The host's switch, injected into the local control routes; no span code calls it."""

    def status(self) -> ProfileStatus:
        """The saved preference plus what collector and writer are actually doing."""
        ...

    async def set_enabled(
        self, enabled: bool, *, expected_revision: int | None = None
    ) -> ProfileStatus:
        """Persist the preference atomically and publish a new collection generation.

        ``expected_revision`` makes a stale GUI write a conflict (``ValueError``); an
        unavailable writer raises ``OSError``. Never raises for a no-op toggle.
        """
        ...


class NullScope:
    """The shared stateless scope of a disabled profiler; entering it costs nothing."""

    __slots__ = ()

    def __enter__(self) -> NullScope:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        return False


NULL_SCOPE = NullScope()
"""The one no-op scope: stateless and immutable, so sharing it is safe."""


class NullProfiler:
    """The OFF fast path: no clock, no id, no ContextVar, no record, no queue.

    This object has no mutable state at all, so the composition root may hand it out when no
    profiling capability was configured. When profiling can be toggled at runtime the injected
    object is the host's collector, whose ``enabled`` is ``False`` and whose methods return the
    same shared no-op scope without touching any state.
    """

    __slots__ = ()

    @property
    def enabled(self) -> bool:
        return False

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
        return _NULL_TRACE

    def span(self, name: str, *, component: Component, attempt: int | None = None) -> ProfileScope:
        return NULL_SCOPE

    def capture(self) -> TraceLink | None:
        return None

    def attach(self, link: TraceLink | None) -> ProfileScope:
        return NULL_SCOPE

    def enqueue(self) -> QueueHandle | None:
        return None

    def adopt(self, handle: QueueHandle | None) -> ProfileScope:
        return NULL_SCOPE

    def observe_usage(self, observation: UsageObservation) -> None:
        return None


class _NullTrace(NullScope):
    """A no-op root trace whose link is always absent."""

    __slots__ = ()

    @property
    def link(self) -> TraceLink | None:
        return None


_NULL_TRACE = _NullTrace()

NULL_PROFILER: Profiler = NullProfiler()
"""The process-wide *stateless* no-op port (not a controller: it holds no configuration)."""


@dataclass(frozen=True, slots=True)
class ProfilingWiring:
    """The one diagnostic capability a component holds: the sink, plus how usage is sourced.

    Every component takes this object rather than a bare ``Profiler`` because a component that
    asks a model must also know *where its numbers come from* (#1530 §8.2): an installation whose
    transport records one atom per real call must not also record the final answer's total, and
    one with only a final total must say so. That is a wiring decision of the composition root,
    never a guess made from a returned zero.

    ``engine_kind`` is a short, non-secret engine family (``openai``, ``claude-code``,
    ``local``); it never carries a model name a user typed, a URL or a key.
    """

    profiler: Profiler = NULL_PROFILER
    usage_source: UsageSource = UsageSource.ADAPTER_AGGREGATE
    """``PROVIDER`` when the transport observer already records every real call's atom."""

    usage_mode: UsageMode = UsageMode.LIVE
    """``REPLAY`` for a cassette run: the recorded tokens are listed, never counted as spend."""

    engine_kind: str = "unknown"
    role: str = "main"

    @property
    def enabled(self) -> bool:
        """Whether collection is on right now, without touching the sink twice."""
        return self.profiler.enabled


NO_PROFILING = ProfilingWiring()
"""The default capability: a stateless no-op sink and no usage claims of its own."""


SPAN_NAMES: frozenset[str] = frozenset(
    {
        # Runtime (#1530 §7)
        "runtime.accept",
        "runtime.queue_wait",
        "runtime.trigger",
        "runtime.attempt",
        "runtime.retry_wait",
        # Core
        "core.handle",
        "core.lock_wait",
        "core.commit",
        "core.wake",
        "core.reply",
        "core.mission_review",
        # Ingestor
        "ingest.prepare",
        "ingest.surface_load",
        "ingest.gate",
        "ingest.intake",
        "ingest.extract",
        "ingest.jurisdiction",
        "ingest.burst_jurisdiction",
        "ingest.batch",
        "ingest.trim",
        # Commander
        "commander.context",
        "commander.decide",
        "commander.assemble",
        "commander.exit_check",
        # HyperAgent
        "model.ask",
        "engine.attempt",
        "engine.repair",
        "engine.retry_wait",
        # Missions
        "missions.proxy.submit",
        "missions.inbox.deliver",
        "missions.control",
        "missions.input",
        "missions.execution",
        "missions.result_submit",
        "missions.harness",
        "missions.artifact_check",
        "missions.stage",
        "missions.stop_confirm",
        "missions.sandbox",
        "missions.checkout",
        # Host and the legacy dispatch path
        "mission_host.dispatch",
        "mission_host.delivery",
        "dispatch.run",
        "dispatch.review",
    }
)
"""Every span name a record may carry: a fixed enumeration, never a dynamic id (tested)."""

UNKNOWN_TRIGGER_KIND = "unknown"
"""The name a trigger outside :data:`TRIGGER_KINDS` is recorded under (#1839)."""

TRIGGER_KINDS: frozenset[str] = frozenset(
    {
        "event",
        "user_message",
        "timer",
        "dispatch_result",
        "surface_change",
        "continuation",
        "mission_message",
        UNKNOWN_TRIGGER_KIND,
    }
)
"""The closed vocabulary a ``trace_start`` names the kind of its trigger with (#1839).

It lives in ``common`` rather than next to the triggers it describes because the record layer
below has to be able to reject a name it does not know, and ``common`` may import nothing: the
mapping from a ``Trigger`` to one of these names stays in ``runtime``.
"""
