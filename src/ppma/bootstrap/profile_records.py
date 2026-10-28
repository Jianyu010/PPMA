"""The bounded record shapes of the internal profiler's JSONL log (#1530 §10).

One record is one line: a fixed event name, fixed component/stage names, random identities, a UTC
timestamp, a duration, a status and reported numbers. Nothing else may enter a record — no prompt,
question, context, answer, reasoning, tool argument, file content or path, work URI, URL, key,
header, environment value or exception message (only a fixed error code or an exception's class
name). Every builder here enforces that bound itself, so a careless caller cannot widen the log.

The three usage rules of §8 are implemented by :class:`UsageTally`: a model call is an atom, a
span's numbers are the inclusive rollup of the atoms under it, and a replay's recorded tokens are
never counted as this run's spend.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from ppma.common.profiling import (
    TRIGGER_KINDS,
    UNKNOWN_TRIGGER_KIND,
    Component,
    UsageMode,
    UsageObservation,
    UsageStatus,
)

SCHEMA_VERSION: Final = 1
"""The log's internal schema version; a reader refuses a line it does not know."""

MAX_TOKEN_CHARS: Final = 40
MAX_KIND_CHARS: Final = 32
MAX_ERROR_CHARS: Final = 40
MAX_LABEL_CHARS: Final = 16
"""A hashed model identity is this long; never a display name a provider chose."""

MAX_CAUSE_COUNT: Final = 10_000
"""How many coalesced causes a wake may report; a count, and the only number this record adds."""

CONTROL_CHARS = re.compile(r"[^a-z0-9_.:-]+")
_HEX = frozenset("0123456789abcdef")


def utc_now() -> str:
    """The only place a wall clock is read: a UTC timestamp for a log line."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def safe_token(value: str, *, limit: int = MAX_TOKEN_CHARS) -> str:
    """A bounded, lower-case identifier: letters, digits, ``_ . : -`` only."""
    cleaned = CONTROL_CHARS.sub("_", value.strip().lower())[:limit]
    return cleaned or "unknown"


def bounded_id(value: str) -> str:
    """An identity kept verbatim and bounded.

    ``trace_id``/``span_id`` are generated ULIDs written as they are; an id that named another
    record must therefore never be case-folded or cleaned, or the join silently fails.
    """
    return value.strip()[:MAX_TOKEN_CHARS]


def hashed_token(value: str | None) -> str | None:
    """Keep a hex digest as it is (the existing ``TRACE_TOKEN``); hash anything else."""
    if not value:
        return None
    text = value.strip().lower()
    if 8 <= len(text) <= 64 and set(text) <= _HEX:
        return text
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def hashed_label(value: str | None) -> str | None:
    """A bounded, non-secret model identity: a short digest, never the provider's display name."""
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:MAX_LABEL_CHARS]


def duration_ms(started_ns: int, ended_ns: int) -> float:
    """A monotonic wall interval in milliseconds; never derived from ``datetime.now()``."""
    return round(max(0, ended_ns - started_ns) / 1_000_000, 3)


@dataclass(slots=True)
class UsageTally:
    """The inclusive token rollup of one span or trace; only atoms ever add to it."""

    known_input_tokens: int = 0
    known_output_tokens: int = 0
    unknown_usage_calls: int = 0
    replay_calls: int = 0
    calls: int = 0
    complete: bool = True

    def add(self, observation: UsageObservation) -> None:
        """Add one atom; a replay adds a call count but no spend, an unknown adds no number."""
        count = observation.calls
        if count < 1:
            # Not a call: a pre-egress refusal records no atom (§6 rule 7). Never floor it to
            # one, which would invent a call the provider never saw.
            return
        self.calls += count
        if observation.mode is UsageMode.REPLAY:
            self.replay_calls += count
            return
        if (
            observation.status is UsageStatus.UNKNOWN
            or observation.input_tokens is None
            or observation.output_tokens is None
        ):
            self.unknown_usage_calls += count
            self.complete = False
            if observation.input_tokens is not None:
                self.known_input_tokens += observation.input_tokens
            if observation.output_tokens is not None:
                self.known_output_tokens += observation.output_tokens
            return
        self.known_input_tokens += observation.input_tokens
        self.known_output_tokens += observation.output_tokens
        if observation.status is not UsageStatus.REPORTED:
            # A partial observation keeps the values it did report and still counts as an
            # unknown call, so a partial total never poses as an exact one (§6 rule 5).
            self.unknown_usage_calls += count
            self.complete = False

    def merge(self, other: UsageTally) -> None:
        """Fold a child's inclusive rollup into its parent, so the parent need not re-walk."""
        self.known_input_tokens += other.known_input_tokens
        self.known_output_tokens += other.known_output_tokens
        self.unknown_usage_calls += other.unknown_usage_calls
        self.replay_calls += other.replay_calls
        self.calls += other.calls
        self.complete = self.complete and other.complete

    def fields(self) -> dict[str, object]:
        """The rollup fields one ``span_end`` or ``trace_summary`` line carries."""
        return {
            "usage_aggregation": "rollup",
            "known_input_tokens": self.known_input_tokens,
            "known_output_tokens": self.known_output_tokens,
            "unknown_usage_calls": self.unknown_usage_calls,
            "replay_calls": self.replay_calls,
            "usage_complete": self.complete,
        }


def trace_start(
    *,
    run_id: str,
    trace_id: str,
    span_id: str,
    kind: str,
    at: str,
    generation: int,
    trigger_token: str | None = None,
    trigger_kind: str | None = None,
    cause_count: int | None = None,
    linked_trace_id: str | None = None,
    linked_span_id: str | None = None,
    recovered: bool = False,
) -> dict[str, object]:
    """The root of one finite execution began."""
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "event": "trace_start",
        "run_id": run_id,
        "trace_id": trace_id,
        "span_id": span_id,
        "kind": safe_token(kind, limit=MAX_KIND_CHARS),
        "at": at,
        "generation": generation,
        "recovered": bool(recovered),
    }
    token = hashed_token(trigger_token)
    if token is not None:
        record["trigger_token"] = token
    if trigger_kind is not None:
        # A name outside the vocabulary is written as ``unknown`` instead of dropped: the reader
        # must still learn that this trace's trigger was not recognised (#1839).
        record["trigger_kind"] = (
            trigger_kind if trigger_kind in TRIGGER_KINDS else UNKNOWN_TRIGGER_KIND
        )
    if cause_count is not None:
        # A wake's coalesced changes: a count, never the cause ids, which name the owner's events.
        record["cause_count"] = max(0, min(int(cause_count), MAX_CAUSE_COUNT))
    if linked_trace_id is not None:
        record["linked_trace_id"] = bounded_id(linked_trace_id)
    if linked_span_id is not None:
        record["linked_span_id"] = bounded_id(linked_span_id)
    return record


def span_end(
    *,
    run_id: str,
    trace_id: str,
    span_id: str,
    parent_span_id: str | None,
    component: Component,
    name: str,
    at: str,
    elapsed_ms: float,
    status: str,
    usage: UsageTally,
    attempt: int | None = None,
    error_class: str | None = None,
    truncated: bool = False,
) -> dict[str, object]:
    """One fixed stage ended: its own wall interval plus the inclusive usage under it."""
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "event": "span_end",
        "run_id": run_id,
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent_span_id,
        "component": str(component),
        "name": name,
        "at": at,
        "duration_ms": elapsed_ms,
        "status": status,
    }
    if attempt is not None:
        record["attempt"] = attempt
    if error_class is not None:
        record["error"] = safe_token(error_class, limit=MAX_ERROR_CHARS)
    record.update(usage.fields())
    if truncated:
        record["truncated"] = True
    return record


def model_usage(
    *,
    run_id: str,
    trace_id: str,
    span_id: str | None,
    usage_id: str,
    at: str,
    observation: UsageObservation,
) -> dict[str, object]:
    """One atomic usage measurement; the only record a total may be added up from."""
    return {
        "schema_version": SCHEMA_VERSION,
        "event": "model_usage",
        "run_id": run_id,
        "trace_id": trace_id,
        "span_id": span_id,
        "usage_id": usage_id,
        "at": at,
        "mode": str(observation.mode),
        "source": str(observation.source),
        "usage_status": str(observation.status),
        "engine_kind": safe_token(observation.engine_kind),
        "role": safe_token(observation.role, limit=MAX_KIND_CHARS),
        "calls": observation.calls,
        "input_tokens": observation.input_tokens,
        "output_tokens": observation.output_tokens,
        "cache_read_tokens": observation.cache_read_tokens,
        "cache_write_tokens": observation.cache_write_tokens,
        "cost_usd": observation.cost_usd,
        "model_label": hashed_label(observation.model_label),
        "engine_internal_breakdown": observation.engine_internal_breakdown,
    }


def trace_summary(
    *,
    run_id: str,
    trace_id: str,
    at: str,
    elapsed_ms: float,
    status: str,
    usage: UsageTally,
    spans: int,
    partial: bool,
    dropped_records: int,
) -> dict[str, object]:
    """The root closed: the trace's own totals, and whether they are complete."""
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "event": "trace_summary",
        "run_id": run_id,
        "trace_id": trace_id,
        "at": at,
        "duration_ms": elapsed_ms,
        "status": status,
        "spans": spans,
        "partial": bool(partial),
        "dropped_records": dropped_records,
    }
    record.update(usage.fields())
    return record


def profiling_state(
    *,
    run_id: str,
    at: str,
    enabled_requested: bool,
    enabled_effective: bool,
    state: str,
    settings_revision: int,
    generation: int,
    dropped_records: int = 0,
    error_code: str | None = None,
) -> dict[str, object]:
    """A switch or writer transition, so a reader can tell a gap from a quiet period."""
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "event": "profiling_state",
        "run_id": run_id,
        "at": at,
        "enabled_requested": bool(enabled_requested),
        "enabled_effective": bool(enabled_effective),
        "state": safe_token(state),
        "settings_revision": settings_revision,
        "generation": generation,
        "dropped_records": dropped_records,
    }
    if error_code is not None:
        record["error_code"] = safe_token(error_code)
    return record


def dropped_summary(
    *,
    run_id: str,
    at: str,
    dropped_records: int,
    dropped_traces: int,
    reason: str,
) -> dict[str, object]:
    """A bounded account of what the collector had to drop, so loss is never silent."""
    return {
        "schema_version": SCHEMA_VERSION,
        "event": "dropped_summary",
        "run_id": run_id,
        "at": at,
        "dropped_records": dropped_records,
        "dropped_traces": dropped_traces,
        "reason": safe_token(reason),
    }


def status_of(error_kind: type[BaseException] | None) -> tuple[str, str | None]:
    """A span's fixed status and, for a failure, only the exception's class name."""
    if error_kind is None:
        return "ok", None
    if issubclass(error_kind, _CANCELLED):
        return "cancelled", None
    return "error", error_kind.__name__


def _cancelled_types() -> tuple[type[BaseException], ...]:
    import asyncio
    import concurrent.futures

    return (asyncio.CancelledError, concurrent.futures.CancelledError)


_CANCELLED = _cancelled_types()
