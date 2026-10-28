"""The internal profiler's host (#1530 §6-§12, §15): collection, bounds, generations, the switch.

Everything here uses a temporary directory, a fake clock and fake ids, so no test can write the
owner's data dir and none needs a model or a network. The port itself (value types, the fixed
vocabulary, the stateless null profiler) is ``tests/common/test_profiling.py``; this file is the
collector, the record shapes, the JSONL writer and the installation switch that owns them.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import stat
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

import ppma.bootstrap as bootstrap_module
from ppma.bootstrap import _profiling
from ppma.bootstrap.data_dir import DataDir
from ppma.bootstrap.profile_collector import (
    FAULT_SUMMARY_SECONDS,
    MAX_ACTIVE_TRACES,
    MAX_SPANS_PER_TRACE,
    ProfileCollector,
)
from ppma.bootstrap.profile_records import SCHEMA_VERSION, UsageTally
from ppma.bootstrap.profile_writer import (
    BACKUP_COUNT,
    MAX_ACTIVE_BYTES,
    MAX_RECORD_BYTES,
    QUEUE_CAPACITY,
    STOP_SECONDS,
    ProfileWriter,
)
from ppma.bootstrap.profiling import (
    ProfilingController,
    _write_all,
    _write_settings,
    provider_observer,
)
from ppma.common.profiling import (
    NO_PROFILING,
    Component,
    ProfilingWiring,
    TraceLink,
    UsageMode,
    UsageObservation,
    UsageSource,
    UsageStatus,
)
from ppma.common.trace import PROFILE_CONTEXT
from ppma.hyper_agent.adapters.agents.llm_client import ProviderUsage
from ppma.runtime.service import Runtime
from tests.profiling_support import RecordingProfiler

DEFAULT_PATH = Path.home() / ".config" / "ppma"

RECORD_KEYS = frozenset(
    {
        # every record
        "schema_version",
        "event",
        "run_id",
        "at",
        # trace_start
        "trace_id",
        "span_id",
        "kind",
        "generation",
        "recovered",
        "trigger_token",
        "trigger_kind",
        "cause_count",
        "linked_trace_id",
        "linked_span_id",
        # span_end
        "parent_span_id",
        "component",
        "name",
        "duration_ms",
        "status",
        "attempt",
        "error",
        "truncated",
        # model_usage
        "usage_id",
        "mode",
        "source",
        "usage_status",
        "engine_kind",
        "role",
        "calls",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cost_usd",
        "model_label",
        "engine_internal_breakdown",
        # the inclusive rollup of span_end and trace_summary
        "usage_aggregation",
        "known_input_tokens",
        "known_output_tokens",
        "unknown_usage_calls",
        "replay_calls",
        "usage_complete",
        # trace_summary, profiling_state, dropped_summary
        "spans",
        "partial",
        "dropped_records",
        "enabled_requested",
        "enabled_effective",
        "state",
        "settings_revision",
        "error_code",
        "dropped_traces",
        "reason",
    }
)
"""Every field the log may carry: nothing here is a prompt, a path, a URL or a message."""


class Clock:
    """A monotonic clock that advances a millisecond per read and counts reads."""

    def __init__(self) -> None:
        self.value = 0
        self.reads = 0

    def __call__(self) -> int:
        self.reads += 1
        self.value += 1_000_000
        return self.value


class Ids:
    """A deterministic id source that counts what was minted."""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        return f"id{self.count:05d}"


class MemoryWriter(ProfileWriter):
    """A writer double: records stay in memory, so no test needs a thread or a file."""

    def __init__(self, *, accepting: bool = True) -> None:
        super().__init__(Path("profile.jsonl"))
        self.records: list[dict[str, object]] = []
        self.accepting = accepting

    def submit(self, record: Mapping[str, object]) -> bool:
        if not self.accepting:
            return False
        self.records.append(dict(record))
        return True

    def of(self, event: str) -> list[dict[str, object]]:
        return [record for record in self.records if record.get("event") == event]

    def named(self, name: str) -> list[dict[str, object]]:
        return [record for record in self.records if record.get("name") == name]

    def degrade(self) -> None:
        """Put the double in the state a failing disk puts a real writer in."""
        self._state = "degraded"
        self._error = "disk_full"
        self._dropped = 3


class DroppingWriter(MemoryWriter):
    """Refuses one event kind, as a full queue refuses whatever record came next."""

    def __init__(self, *, drop: str) -> None:
        super().__init__()
        self.drop = drop

    def submit(self, record: Mapping[str, object]) -> bool:
        if record.get("event") == self.drop:
            return False
        return super().submit(record)


class StoppingWriter(MemoryWriter):
    """A writer whose ``stop`` began: its first bound is missed, the second finds it gone.

    ``leaves=False`` is the pathological owner that never closes its file at all. It has no
    thread of its own, so a test can model the stop-timeout state without one.
    """

    def __init__(self, *, leaves: bool = True) -> None:
        super().__init__()
        self.leaves = leaves
        self.stops = 0

    @property
    def running(self) -> bool:
        # Alive after the first stop, gone after the second (the real thread's drain order).
        return self.stops < 2 if self.leaves else True

    def stop(self, *, timeout: float = STOP_SECONDS) -> bool:
        self.stops += 1
        self._closing.set()
        return not self.running


def number(record: Mapping[str, object], key: str) -> int:
    """One counted field of a record, checked before it is used as a number."""
    value = record[key]
    assert isinstance(value, int), (key, value)
    assert not isinstance(value, bool), (key, value)
    return value


def measure(record: Mapping[str, object], key: str) -> float:
    """One measured field of a record (a duration), checked before it is compared."""
    value = record[key]
    assert isinstance(value, int | float), (key, value)
    assert not isinstance(value, bool), (key, value)
    return float(value)


def make(
    writer: ProfileWriter | None = None,
    *,
    enabled: bool = True,
    active_traces: int | None = None,
    spans_per_trace: int | None = None,
) -> tuple[ProfileCollector, Clock, Ids]:
    """A collector on a fake clock and id source, optionally enabled with a writer."""
    clock, ids = Clock(), Ids()
    host = ProfileCollector(
        run_id="run-test",
        new_id=ids,
        now=clock,
        active_traces=MAX_ACTIVE_TRACES if active_traces is None else active_traces,
        spans_per_trace=MAX_SPANS_PER_TRACE if spans_per_trace is None else spans_per_trace,
    )
    if writer is not None:
        host.set_writer(writer)
    if enabled:
        host.set_enabled(True)
    return host, clock, ids


# ---------------------------------------------------------------------- the OFF fast path (T01)


def test_the_off_path_reads_no_clock_and_mints_no_id() -> None:
    """OFF is one attribute read: no clock, no id, no ContextVar, no dict, no queue (#1530 §5)."""
    clock, ids = Clock(), Ids()
    host = ProfileCollector(run_id="run-test", new_id=ids, now=clock)
    assert host.enabled is False
    root = host.trace("dispatch.run")
    assert root.link is None
    with root, host.span("core.handle", component=Component.CORE):
        assert host.capture() is None
        host.observe_usage(UsageObservation(input_tokens=1, output_tokens=1))
    assert host.enqueue() is None
    assert host.attach(host.capture()) is not None
    assert host.adopt(None) is not None
    assert (clock.reads, ids.count) == (0, 0)
    assert (host.dropped_records, host.active_traces, host.generation) == (0, 0, 0)
    assert PROFILE_CONTEXT.get() is None


# ---------------------------------------------------------------------- one span is one record


def test_one_finished_span_is_one_bounded_line() -> None:
    """The record carries the fixed fields and a real interval, and nothing else (#1530 §10)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with (
        host.trace("runtime.accept", trigger_token="a" * 64),
        host.span("core.handle", component=Component.CORE),
    ):
        pass
    assert [record["event"] for record in writer.records] == [
        "trace_start",
        "span_end",
        "trace_summary",
    ]
    start, span, summary = writer.records
    assert start["schema_version"] == SCHEMA_VERSION
    assert start["run_id"] == "run-test"
    assert start["trigger_token"] == "a" * 64  # the existing hashed token, kept as it is
    assert str(start["at"]).endswith("Z")  # UTC only, never a local time
    assert span["component"] == "core"
    assert span["name"] == "core.handle"
    assert span["status"] == "ok"
    assert span["parent_span_id"] == start["span_id"]
    assert span["duration_ms"] == 1.0  # the fake clock advances exactly one millisecond
    assert summary["spans"] == 1
    assert summary["partial"] is False
    assert summary["status"] == "ok"


def test_a_trace_inside_a_live_trace_joins_it_instead_of_opening_a_second_root() -> None:
    """One finite execution is one root: a nested ``trace()`` must not double record it (§6)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    outer = host.trace("runtime.accept")
    with outer:
        inner = host.trace("dispatch.run")
        with inner:
            pass
    assert outer.link is not None
    assert inner.link is not None
    assert inner.link.trace_id == outer.link.trace_id
    assert len(writer.of("trace_start")) == 1
    assert len(writer.of("trace_summary")) == 1


# ---------------------------------------------------------------------- the token rules (T08, T11)


def test_spend_is_input_plus_output_and_cache_is_a_subset_of_input() -> None:
    """Cache reads and writes are reported subsets of the prompt, never added again (§8)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    observation = UsageObservation(
        mode=UsageMode.LIVE,
        source=UsageSource.PROVIDER,
        status=UsageStatus.REPORTED,
        engine_kind="openai",
        role="main",
        input_tokens=100,
        output_tokens=20,
        cache_read_tokens=60,
        cache_write_tokens=10,
        calls=1,
    )
    with host.trace("dispatch.run"), host.span("model.ask", component=Component.HYPER_AGENT):
        host.observe_usage(observation)

    atom = writer.of("model_usage")[0]
    assert (atom["input_tokens"], atom["output_tokens"]) == (100, 20)
    assert (atom["cache_read_tokens"], atom["cache_write_tokens"]) == (60, 10)
    assert (atom["source"], atom["mode"], atom["calls"]) == ("provider", "live", 1)

    span = writer.named("model.ask")[0]
    assert span["usage_aggregation"] == "rollup"
    assert (span["known_input_tokens"], span["known_output_tokens"]) == (100, 20)
    summary = writer.of("trace_summary")[0]
    assert (summary["known_input_tokens"], summary["known_output_tokens"]) == (100, 20)
    assert number(summary, "known_input_tokens") + number(summary, "known_output_tokens") == 120


def test_a_parent_rolls_up_its_child_and_never_adds_a_second_copy() -> None:
    """Only atoms add; a parent's number is the inclusive rollup of the atoms under it (§8)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with (
        host.trace("dispatch.run"),
        host.span("model.ask", component=Component.HYPER_AGENT),
        host.span("engine.attempt", component=Component.HYPER_AGENT, attempt=2),
    ):
        host.observe_usage(UsageObservation(input_tokens=30, output_tokens=5))

    attempt = writer.named("engine.attempt")[0]
    ask = writer.named("model.ask")[0]
    assert attempt["attempt"] == 2
    assert (attempt["known_input_tokens"], attempt["known_output_tokens"]) == (30, 5)
    assert (ask["known_input_tokens"], ask["known_output_tokens"]) == (30, 5)
    summary = writer.of("trace_summary")[0]
    assert (summary["known_input_tokens"], summary["known_output_tokens"]) == (30, 5)
    assert sum(number(record, "calls") for record in writer.of("model_usage")) == 1


def test_a_replay_lists_its_recorded_tokens_and_spends_nothing() -> None:
    """A cassette hit spent nothing: its tokens are listed, never added to this run (§8)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("dispatch.run"), host.span("model.ask", component=Component.HYPER_AGENT):
        host.observe_usage(
            UsageObservation(
                mode=UsageMode.REPLAY,
                status=UsageStatus.REPORTED,
                input_tokens=900,
                output_tokens=100,
            )
        )
    atom = writer.of("model_usage")[0]
    assert atom["mode"] == "replay"
    assert (atom["input_tokens"], atom["output_tokens"]) == (900, 100)
    summary = writer.of("trace_summary")[0]
    assert (summary["known_input_tokens"], summary["known_output_tokens"]) == (0, 0)
    assert summary["replay_calls"] == 1
    assert summary["usage_complete"] is True


def test_the_tally_never_mistakes_a_default_for_a_measurement() -> None:
    """A reported zero is a measurement, an absent field is unknown, a partial says both (§8)."""
    reported = UsageTally()
    reported.add(UsageObservation(input_tokens=0, output_tokens=0))
    assert (reported.calls, reported.unknown_usage_calls, reported.complete) == (1, 0, True)
    assert (reported.known_input_tokens, reported.known_output_tokens) == (0, 0)

    unknown = UsageTally()
    unknown.add(UsageObservation())
    assert (unknown.calls, unknown.unknown_usage_calls, unknown.complete) == (1, 1, False)
    assert (unknown.known_input_tokens, unknown.known_output_tokens) == (0, 0)

    partial = UsageTally()
    partial.add(UsageObservation(status=UsageStatus.PARTIAL, input_tokens=7, output_tokens=None))
    assert (partial.known_input_tokens, partial.known_output_tokens) == (7, 0)
    assert partial.unknown_usage_calls == 1
    assert partial.complete is False

    # Both counts present but the cost unknown is still a partial call: the two honesty
    # signals must agree, so it counts as an unknown call as well (F16).
    counted = UsageTally()
    counted.add(UsageObservation(status=UsageStatus.PARTIAL, input_tokens=7, output_tokens=3))
    assert (counted.known_input_tokens, counted.known_output_tokens) == (7, 3)
    assert (counted.calls, counted.unknown_usage_calls, counted.complete) == (1, 1, False)

    replay = UsageTally()
    replay.add(UsageObservation(mode=UsageMode.REPLAY, input_tokens=5, output_tokens=5))
    assert (replay.calls, replay.replay_calls, replay.complete) == (1, 1, True)
    assert (replay.known_input_tokens, replay.known_output_tokens) == (0, 0)


def test_an_unknown_call_is_not_a_reported_zero_on_the_wire() -> None:
    """The log says ``unknown`` and ``usage_complete: false`` rather than a spent zero (§8)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("dispatch.run"), host.span("model.ask", component=Component.HYPER_AGENT):
        host.observe_usage(UsageObservation(status=UsageStatus.UNKNOWN))
    atom = writer.of("model_usage")[0]
    assert atom["usage_status"] == "unknown"
    assert atom["input_tokens"] is None
    assert atom["output_tokens"] is None
    span = writer.named("model.ask")[0]
    assert (span["unknown_usage_calls"], span["usage_complete"]) == (1, False)
    summary = writer.of("trace_summary")[0]
    assert summary["usage_complete"] is False
    assert (summary["known_input_tokens"], summary["known_output_tokens"]) == (0, 0)


# ---------------------------------------------------------------------- one atom per real call


def test_the_provider_observer_records_one_atom_per_call_and_nothing_when_off() -> None:
    """With a transport observer, the host—not the Core—owns the atom, exactly once (§8.2)."""
    recorder = RecordingProfiler(on=True)
    wiring = ProfilingWiring(
        profiler=recorder,
        usage_source=UsageSource.PROVIDER,
        usage_mode=UsageMode.LIVE,
        engine_kind="openai",
        role="main",
    )
    provider_observer(wiring)(
        ProviderUsage(
            input_tokens=11,
            output_tokens=2,
            cache_read_tokens=4,
            cache_write_tokens=0,
            status=UsageStatus.REPORTED,
            model_label="a-provider-model-name",
        )
    )
    assert len(recorder.usage) == 1
    atom = recorder.usage[0]
    assert (atom.source, atom.status, atom.calls) == (UsageSource.PROVIDER, UsageStatus.REPORTED, 1)
    assert (atom.input_tokens, atom.output_tokens, atom.cache_read_tokens) == (11, 2, 4)
    assert atom.engine_kind == "openai"
    assert atom.role == "main"
    assert atom.model_label == "a-provider-model-name"  # hashed when it reaches a record

    off = RecordingProfiler(on=False)
    provider_observer(ProfilingWiring(profiler=off))(
        ProviderUsage(
            input_tokens=None,
            output_tokens=None,
            cache_read_tokens=None,
            cache_write_tokens=None,
            status=UsageStatus.UNKNOWN,
        )
    )
    assert off.usage == []
    assert off.calls_when_off == 0  # one attribute read, no port call


def test_the_default_capability_claims_no_provider_atoms() -> None:
    """An installation with no observer must not pretend the transport measured anything."""
    assert NO_PROFILING.usage_source is UsageSource.ADAPTER_AGGREGATE
    assert NO_PROFILING.profiler.enabled is False


# ---------------------------------------------------------------------- generations (T14)


def test_switching_off_closes_open_traces_as_stopped_and_incomplete() -> None:
    """A trace cut by a toggle says so; it is never reported as a finished execution (§12)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("runtime.accept"):
        host.set_enabled(False)
    summaries = writer.of("trace_summary")
    assert len(summaries) == 1
    assert summaries[0]["status"] == "profiling_stopped"
    assert summaries[0]["partial"] is True
    assert host.active_traces == 0


def test_a_handle_from_an_older_generation_is_never_adopted() -> None:
    """Work enqueued before a toggle belonged to a stopped trace: it stays stopped (§12)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("runtime.accept"):
        handle = host.enqueue()
        assert handle is not None
        generation = handle.generation
    host.set_enabled(False)
    host.set_enabled(True)
    assert host.generation > generation
    with host.adopt(handle):
        host.observe_usage(UsageObservation(input_tokens=5, output_tokens=5))
    assert writer.named("runtime.queue_wait") == []
    assert writer.of("model_usage") == []


def test_an_adopted_item_restores_its_trace_and_measures_the_queue_wait() -> None:
    """The worker that dequeues an item rejoins the submitter's trace and its wait is real (§6)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    root = host.trace("runtime.accept")
    with root:
        handle = host.enqueue()
        assert handle is not None
        with (
            host.adopt(handle),
            host.span("runtime.attempt", component=Component.RUNTIME, attempt=1),
        ):
            pass
    wait = writer.named("runtime.queue_wait")[0]
    attempt = writer.named("runtime.attempt")[0]
    assert wait["component"] == "runtime"
    assert measure(wait, "duration_ms") >= 0
    assert attempt["trace_id"] == wait["trace_id"]
    assert root.link is not None
    assert wait["parent_span_id"] == root.link.span_id
    assert attempt["parent_span_id"] == root.link.span_id


# ---------------------------------------------------------------------- bounds and loss (T16)


def test_without_a_writer_every_record_is_counted_as_dropped() -> None:
    """Nothing is silently discarded: collection can be on with no sink and says so."""
    host, _, _ = make(None)
    with host.trace("runtime.accept"), host.span("core.handle", component=Component.CORE):
        pass
    assert host.dropped_records >= 3


def test_a_full_writer_makes_the_loss_visible_and_never_fails_the_call() -> None:
    """A refused record marks the trace partial; the business body still runs normally (§11)."""
    writer = DroppingWriter(drop="span_end")
    host, _, _ = make(writer)
    ran = False
    with host.trace("runtime.accept"), host.span("core.handle", component=Component.CORE):
        ran = True
    assert ran
    summary = writer.of("trace_summary")[0]
    assert summary["partial"] is True
    assert summary["dropped_records"] == 1


def test_a_trace_is_truncated_at_its_span_bound_and_says_so() -> None:
    """The span tree is bounded: past the bound the trace is truncated, not unbounded (§11)."""
    assert MAX_SPANS_PER_TRACE == 512
    writer = MemoryWriter()
    host, _, _ = make(writer, spans_per_trace=3)
    with host.trace("dispatch.run"):
        for _ in range(6):
            with host.span("core.handle", component=Component.CORE):
                pass
    assert len(writer.named("core.handle")) == 3
    summary = writer.of("trace_summary")[0]
    assert summary["spans"] == 3
    assert summary["partial"] is True
    assert summary["dropped_records"] == 3


def test_live_traces_are_bounded_and_the_overflow_is_counted() -> None:
    """At most 128 traces are live; the rest are dropped with a counter, never queued (§11)."""
    assert MAX_ACTIVE_TRACES == 128
    writer = MemoryWriter()
    host, _, _ = make(writer, active_traces=2)
    roots = []
    for _ in range(3):
        root = host.trace("dispatch.run")
        # Each root belongs to its own task: entering in a fresh context is what a task does.
        contextvars.Context().run(root.__enter__)
        roots.append(root)
    assert host.active_traces == 2
    assert [root.link is not None for root in roots] == [True, True, False]
    for root in roots:
        root.__exit__(None, None, None)
    assert host.active_traces == 0
    assert host.dropped_records == 1


def test_a_failing_span_records_only_the_class_name_and_propagates_the_error() -> None:
    """Diagnostics never swallow a failure and never copy its message into the log (§10)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with (
        pytest.raises(ValueError, match="must not reach"),
        host.trace("dispatch.run"),
        host.span("core.handle", component=Component.CORE),
    ):
        raise ValueError("a secret like sk-123 must not reach the log")
    span = writer.named("core.handle")[0]
    assert span["status"] == "error"
    assert span["error"] == "valueerror"
    assert "sk-123" not in json.dumps(writer.records)
    assert "must not reach" not in json.dumps(writer.records)
    assert writer.of("trace_summary")[0]["status"] == "error"


def test_a_cancelled_span_is_cancelled_and_not_an_error() -> None:
    """A cancellation is a real outcome, reported as such, and it keeps propagating (§10)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with (
        pytest.raises(asyncio.CancelledError),
        host.trace("dispatch.run"),
        host.span("core.handle", component=Component.CORE),
    ):
        raise asyncio.CancelledError
    span = writer.named("core.handle")[0]
    assert span["status"] == "cancelled"
    assert "error" not in span


def test_an_unknown_span_name_is_refused_and_only_reported_once_a_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A typo cannot enter the log, and a broken call site cannot flood the ordinary log."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with caplog.at_level("WARNING", logger="ppma.profiling"), host.trace("dispatch.run"):
        for _ in range(5):
            with host.span("core.guess", component=Component.CORE):
                pass
    assert writer.named("core.guess") == []
    faults = [record for record in caplog.records if "unknown_span_name" in record.getMessage()]
    assert len(faults) == 1
    assert FAULT_SUMMARY_SECONDS == 60.0


# ---------------------------------------------------------------------- the record bound (§10)


def test_a_record_carries_only_bounded_fields_and_never_a_payload() -> None:
    """No prompt, answer, path, URL or user text can enter a record: the shapes forbid it."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("core.handle", trigger_token="f" * 64):
        with host.span("model.ask", component=Component.HYPER_AGENT):
            host.observe_usage(
                UsageObservation(
                    input_tokens=1,
                    output_tokens=1,
                    model_label="a-real-model-name-a-user-typed",
                )
            )
        with host.span("core.commit", component=Component.CORE):
            pass
    for record in writer.records:
        assert set(record) <= RECORD_KEYS, set(record) - RECORD_KEYS
        assert all(not isinstance(value, (dict, list)) for value in record.values()), record
        assert "a-real-model-name" not in json.dumps(record)
    atom = writer.of("model_usage")[0]
    assert re.fullmatch(r"[0-9a-f]{16}", str(atom["model_label"]))


def test_a_trigger_token_that_is_not_a_digest_is_hashed_not_copied() -> None:
    """The log keeps the existing hashed token; anything else is digested, never stored (§10)."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("dispatch.run", trigger_token="a user's own words"):
        pass
    token = str(writer.of("trace_start")[0]["trigger_token"])
    assert token != "a user's own words"
    assert re.fullmatch(r"[0-9a-f]{32}", token)


def test_a_trigger_kind_outside_the_vocabulary_is_recorded_as_unknown() -> None:
    """#1839: a name the record layer does not know becomes ``unknown``, never a stored string."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("runtime.accept", trigger_kind="a user's own words", cause_count=4):
        pass
    record = writer.of("trace_start")[0]
    assert record["trigger_kind"] == "unknown"
    assert record["cause_count"] == 4


def test_a_trace_with_no_trigger_kind_records_no_field() -> None:
    """A root that is not an accepted trigger (a dispatch, a delivery) says nothing about one."""
    writer = MemoryWriter()
    host, _, _ = make(writer)
    with host.trace("dispatch.run"):
        pass
    record = writer.of("trace_start")[0]
    assert "trigger_kind" not in record
    assert "cause_count" not in record


def test_a_linked_id_is_kept_verbatim_so_it_joins_its_own_trace() -> None:
    """A link names another record by its id: lower-casing it would silently break the join.

    ``trace_id``/``span_id`` are generated ULIDs, written as they are. The ids a
    ``linked_trace_id`` names must survive untouched, or a reader can never connect a dispatch
    to the trigger that asked for it.
    """
    writer = MemoryWriter()
    host, _, _ = make(writer)
    cause = TraceLink(trace_id="01JBQ8Z0K3M4N5P6Q7R8S9T0VW", span_id="01JBQ8Z0K3M4N5P6Q7R8S9T0VX")
    with host.trace("dispatch.run", linked=cause):
        pass
    record = writer.of("trace_start")[0]
    assert record["linked_trace_id"] == cause.trace_id
    assert record["linked_span_id"] == cause.span_id


def test_no_profiling_module_computes_a_delta_of_global_tallies() -> None:
    """§8 forbids ``after - before``: a call is an atom, not a difference of running totals."""
    banned = ("global_tally", "total_tokens", "after_global", "before_global", "used_tokens")
    root = Path(__file__).resolve().parents[2] / "src" / "ppma"
    files = [
        *(root / "common" / "profiling.py",),
        *(root / "api" / "profiling.py",),
        *sorted((root / "bootstrap").glob("profil*.py")),
    ]
    assert len(files) == 6
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert [word for word in banned if word in text] == [], path


# ---------------------------------------------------------------------- the writer (T16, T17)


def test_the_writer_rotates_and_keeps_a_bounded_number_of_files(tmp_path: Path) -> None:
    """The log is bounded on disk: one active file and at most four rotations (§11)."""
    assert (MAX_ACTIVE_BYTES, BACKUP_COUNT, QUEUE_CAPACITY) == (10 * 1024 * 1024, 4, 4096)
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(
        log, max_active_bytes=300, backup_count=2, flush_records=1, flush_seconds=0.01
    )
    writer.start()
    for index in range(40):
        assert writer.submit(
            {"schema_version": 1, "event": "span_end", "name": f"n{index:04d}", "pad": "y" * 40}
        )
    assert writer.stop(timeout=5.0) is True
    files = sorted(path.name for path in log.parent.iterdir())
    assert files == ["profile.jsonl", "profile.jsonl.1", "profile.jsonl.2"]
    assert stat.S_IMODE(log.stat().st_mode) == 0o600


def test_a_record_over_the_size_bound_is_dropped_and_counted(tmp_path: Path) -> None:
    """One oversized record is dropped, not grown, and the next one still lands (§11)."""
    assert MAX_RECORD_BYTES == 2048
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, max_record_bytes=120, flush_records=1, flush_seconds=0.01)
    writer.start()
    assert writer.submit({"schema_version": 1, "event": "span_end", "pad": "x" * 400}) is True
    assert writer.submit({"schema_version": 1, "event": "trace_summary"}) is True
    # The oversized record was accepted and then refused, so the log is not complete: ``stop``
    # says so rather than reporting a clean flush the file never received.
    assert writer.stop(timeout=5.0) is False
    assert writer.state == "stopped"  # a dropped record is not a failing disk
    assert writer.written_records == 1
    assert writer.dropped_records == 1
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "trace_summary"


def test_a_torn_last_line_never_swallows_the_next_record(tmp_path: Path) -> None:
    """A crash mid-write leaves one unparsable line, not a corrupted next record (§11)."""
    log = tmp_path / "logs" / "profile.jsonl"
    log.parent.mkdir(parents=True)
    log.write_bytes(b'{"schema_version":1,"event":"sp')
    writer = ProfileWriter(log, flush_records=1, flush_seconds=0.01)
    writer.start()
    assert writer.submit({"schema_version": 1, "event": "trace_summary", "spans": 0}) is True
    assert writer.stop(timeout=5.0) is True
    raw = log.read_bytes()
    assert raw.startswith(b'{"schema_version":1,"event":"sp\n')
    assert json.loads(raw.splitlines()[-1])["event"] == "trace_summary"


def test_the_log_is_written_with_lf_endings_on_every_platform(tmp_path: Path) -> None:
    """A byte payload through a text-mode descriptor gains CRLF on Windows (#466).

    ``os.open`` without ``O_BINARY`` opens in text mode there, so every record would carry
    ``\\r\\n`` — endings no POSIX run writes, and two bytes a size bound does not expect.
    """
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, flush_records=1, flush_seconds=0.01)
    writer.start()
    assert writer.submit({"schema_version": 1, "event": "trace_summary"}) is True
    assert writer.stop(timeout=5.0) is True
    raw = log.read_bytes()
    assert raw.endswith(b"}\n")
    assert b"\r" not in raw


def test_a_writer_that_cannot_write_degrades_and_never_claims_a_flush(tmp_path: Path) -> None:
    """A refused disk is visible and bounded: one fixed code, counted loss, no false success."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root may write into a read-only directory")
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, max_active_bytes=1, flush_records=1, flush_seconds=0.01)
    writer.start()
    os.chmod(log.parent, 0o500)
    try:
        assert writer.submit({"schema_version": 1, "event": "span_end"}) is True
        deadline = time.monotonic() + 5.0
        while writer.state == "writing" and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        os.chmod(log.parent, 0o700)
    assert writer.state == "degraded"
    assert writer.last_error_code in {"permission_denied", "write_failed"}
    assert writer.dropped_records >= 1
    assert writer.stop(timeout=5.0) is False


def test_a_short_write_is_completed_not_accepted_as_a_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``os.write`` may write fewer bytes than asked; the rest is written, not silently lost.

    A refused write is counted, but a *short* one is not a refusal: treating the first three
    bytes as the whole batch would leave a torn line on disk and report a flush the file never
    received (§11, T16).
    """
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, flush_records=1, flush_seconds=0.01)
    writer.start()
    real_write = os.write

    def short_write(fd: int, data: object) -> int:
        return real_write(fd, memoryview(data)[:3])  # type: ignore[arg-type]

    # The writer writes with ``os.write`` on its own descriptor; patch the call itself so a
    # short write is what it really gets, not a mock of its own loop.
    monkeypatch.setattr(os, "write", short_write)
    try:
        assert writer.submit({"schema_version": 1, "event": "trace_summary", "spans": 0}) is True
        deadline = time.monotonic() + 5.0
        while writer.written_records == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        monkeypatch.setattr(os, "write", real_write)
    assert writer.written_records == 1
    line = log.read_text(encoding="utf-8").strip()
    assert json.loads(line)["event"] == "trace_summary"
    assert writer.stop(timeout=5.0) is True


def test_a_writer_that_was_never_started_accepts_nothing() -> None:
    """Collection only starts with a real file: an unstarted writer refuses every record."""
    writer = ProfileWriter(Path("unused.jsonl"))
    assert writer.submit({"schema_version": 1, "event": "span_end"}) is False
    assert writer.state == "idle"
    assert writer.stop() is True


# ---------------------------------------------------------------------- the switch (§12, T17)


def _writer_threads() -> list[threading.Thread]:
    """The writer threads alive right now, so a leaked writer is visible as an extra one."""
    return [thread for thread in threading.enumerate() if thread.name == "ppma-profile-writer"]


#: Every controller a test built, so teardown can stop the ones a test left collecting.
_controllers: list[ProfilingController] = []


def _controller(*, settings_path: Path, log_path: Path) -> ProfilingController:
    controller = ProfilingController(settings_path=settings_path, log_path=log_path)
    _controllers.append(controller)
    return controller


@pytest.fixture(autouse=True)
def _stop_collecting_after_each_test(tmp_path: Path) -> Iterator[None]:
    """Stop what a test left on: a live writer would keep writing into a directory pytest deletes.

    ``tmp_path`` is requested so this fixture is set up after it and torn down before it, which is
    what lets a late ``shutdown`` still drain into a directory that exists.
    """
    del tmp_path  # requested for its ordering only
    yield
    while _controllers:
        _controllers.pop().shutdown()


def controller_at(tmp_path: Path) -> tuple[ProfilingController, Path, Path]:
    """A controller on temporary paths: the preference beside ``engines.json``, the log in data."""
    settings = tmp_path / "config" / "profiling.json"
    log = tmp_path / "data" / "logs" / "profile.jsonl"
    return _controller(settings_path=settings, log_path=log), settings, log


def test_the_switch_starts_off_and_reading_it_starts_nothing(tmp_path: Path) -> None:
    """``GET`` may never start collection, and no saved preference means off (§12)."""
    controller, settings, log = controller_at(tmp_path)
    asyncio.run(controller.start())
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (
        False,
        False,
        "off",
    )
    assert status.settings_revision == 0
    assert status.log_path == str(log)
    assert status.active_traces == 0
    assert not log.exists()
    assert not settings.exists()
    assert controller.profiler.enabled is False


def test_a_toggle_is_saved_owner_only_and_each_write_bumps_the_revision(tmp_path: Path) -> None:
    """The preference is its own small file, replaced atomically with owner-only bits (§12)."""
    controller, settings, log = controller_at(tmp_path)
    asyncio.run(controller.start())

    on = asyncio.run(controller.set_enabled(True))
    assert (on.enabled_requested, on.enabled_effective, on.state) == (True, True, "on")
    assert on.settings_revision == 1
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "revision": 1,
        "enabled": True,
    }
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert controller.collector.enabled is True

    off = asyncio.run(controller.set_enabled(False, expected_revision=1))
    assert (off.enabled_requested, off.enabled_effective, off.state) == (False, False, "off")
    assert off.settings_revision == 2
    assert json.loads(settings.read_text(encoding="utf-8"))["enabled"] is False
    assert controller.collector.enabled is False

    assert controller.shutdown() is True
    events = [
        json.loads(line)["event"]
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert events == ["profiling_state", "profiling_state"]


def test_a_stale_revision_is_a_conflict_and_changes_nothing(tmp_path: Path) -> None:
    """A GUI write from a stale read is refused, so two windows cannot fight (§12)."""
    controller, settings, _ = controller_at(tmp_path)
    asyncio.run(controller.start())
    asyncio.run(controller.set_enabled(True))
    with pytest.raises(ValueError, match="conflict"):
        asyncio.run(controller.set_enabled(False, expected_revision=0))
    assert controller.collector.enabled is True
    assert json.loads(settings.read_text(encoding="utf-8"))["revision"] == 1


def test_a_saved_preference_is_restored_and_unreadable_settings_are_an_error(
    tmp_path: Path,
) -> None:
    """The switch survives a restart; a corrupt file is reported, not read as "off" (§12)."""
    controller, settings, _ = controller_at(tmp_path)
    asyncio.run(controller.start())
    asyncio.run(controller.set_enabled(True))
    assert controller.shutdown() is True

    restored, _, _ = controller_at(tmp_path)
    asyncio.run(restored.start())
    status = restored.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (True, True, "on")
    assert status.settings_revision == 1
    assert restored.shutdown() is True

    corrupt = '{"schema_version": 1, "revision": "seven", "enabled": true}'
    settings.write_text(corrupt, encoding="utf-8")
    broken, _, _ = controller_at(tmp_path)
    asyncio.run(broken.start())
    status = broken.status()
    assert status.state == "error"
    assert status.enabled_effective is False
    assert status.last_error_code == "settings_corrupt"
    assert broken.collector.enabled is False
    assert settings.read_text(encoding="utf-8") == corrupt  # never rewritten by a failed read
    assert broken.shutdown() is True


def test_a_requested_switch_that_cannot_open_its_log_is_an_error_not_an_on(
    tmp_path: Path,
) -> None:
    """Requested but not effective is a state the GUI must see, not a bare saved boolean (§12)."""
    settings = tmp_path / "config" / "profiling.json"
    settings.parent.mkdir(parents=True)
    saved = '{"schema_version": 1, "revision": 4, "enabled": true}'
    settings.write_text(saved, encoding="utf-8")
    log = tmp_path / "data" / "logs"
    log.mkdir(parents=True)  # a directory where the log file must be
    controller = _controller(settings_path=settings, log_path=log)
    asyncio.run(controller.start())
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (
        True,
        False,
        "error",
    )
    assert status.last_error_code == "unwritable"
    assert controller.collector.enabled is False
    assert settings.read_text(encoding="utf-8") == saved


def test_an_enable_that_cannot_be_saved_leaves_collection_off(tmp_path: Path) -> None:
    """A switch that cannot persist is a failure, not a quiet success (§12)."""
    blocker = tmp_path / "config"
    blocker.write_text("not a directory", encoding="utf-8")
    controller = _controller(
        settings_path=blocker / "profiling.json",
        log_path=tmp_path / "data" / "logs" / "profile.jsonl",
    )
    asyncio.run(controller.start())
    with pytest.raises((NotADirectoryError, FileExistsError)):
        asyncio.run(controller.set_enabled(True))
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective) == (False, False)
    assert status.state == "error"
    assert controller.collector.enabled is False
    assert controller.shutdown() is True


def test_the_status_reports_a_degraded_writer_as_not_effective(tmp_path: Path) -> None:
    """A degraded writer is neither "on" nor "off": the GUI must show the real state (§12)."""
    controller, settings, _ = controller_at(tmp_path)
    settings.parent.mkdir(parents=True)
    settings.write_text('{"schema_version": 1, "revision": 2, "enabled": true}', encoding="utf-8")
    asyncio.run(controller.start())
    started = controller._writer
    assert started is not None, "an enabled preference must have started a real writer"
    writer = MemoryWriter()
    writer.degrade()
    controller._writer = writer  # the only seam: status() maps the writer it actually holds
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (
        True,
        False,
        "degraded",
    )
    assert status.last_error_code == "disk_full"
    assert status.dropped_records >= 3
    assert started.stop(timeout=5.0) is True  # the replaced writer still owns a thread to close


def test_a_stop_that_missed_its_bound_is_never_reported_as_on(tmp_path: Path) -> None:
    """F32: a shutdown that could not close the log must not leave the switch saying "on"."""
    controller, _, _ = controller_at(tmp_path)
    asyncio.run(controller.start())
    asyncio.run(controller.set_enabled(True))
    real = controller._writer
    assert real is not None
    controller._writer = StoppingWriter()  # the seam: a stop that missed its one-second bound
    assert real.stop(timeout=5.0) is True

    assert controller.shutdown() is False  # the log could not be drained in time
    status = controller.status()
    # The owner never switched it off, and nothing is being collected: "on" would hide that
    # every later record is refused and only counted as dropped.
    assert (status.enabled_requested, status.enabled_effective, status.state) == (
        True,
        False,
        "degraded",
    )
    assert status.last_error_code == "stop_timeout"


def test_an_enable_waits_out_a_writer_whose_stop_began_and_replaces_it(tmp_path: Path) -> None:
    """F32: an enable must never reuse a writer that is already leaving."""
    controller, _, log = controller_at(tmp_path)
    asyncio.run(controller.start())
    writer = StoppingWriter()
    controller._writer = writer
    controller._requested = True
    controller._collector.set_writer(writer)
    controller._collector.set_enabled(True)

    off = asyncio.run(controller.set_enabled(False))
    assert (off.enabled_requested, off.enabled_effective, off.state) == (False, False, "degraded")
    assert writer.stops == 1

    on = asyncio.run(controller.set_enabled(True))
    assert (on.enabled_requested, on.enabled_effective, on.state) == (True, True, "on")
    assert writer.stops == 2, "the old writer was waited out, not handed the new generation"
    assert controller._writer is not writer
    replacement = controller._writer
    assert replacement is not None
    assert replacement.running
    assert controller.collector.enabled is True
    assert log.exists()  # the replacement opened its own log on the same path
    assert controller.shutdown() is True


def test_an_enable_is_refused_while_the_old_writer_will_not_leave(tmp_path: Path) -> None:
    """F32: a second writer would rotate the log under the first, so the switch refuses."""
    controller, _, _ = controller_at(tmp_path)
    asyncio.run(controller.start())
    writer = StoppingWriter(leaves=False)
    controller._writer = writer
    controller._requested = True
    controller._collector.set_writer(writer)
    controller._collector.set_enabled(True)

    off = asyncio.run(controller.set_enabled(False))
    assert (off.enabled_requested, off.enabled_effective, off.state) == (False, False, "degraded")

    with pytest.raises(OSError, match="has not closed"):
        asyncio.run(controller.set_enabled(True))
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (
        False,
        False,
        "degraded",
    )
    assert status.last_error_code == "stop_timeout"
    assert controller.collector.enabled is False
    assert controller._writer is writer


def test_a_start_cannot_replace_the_writer_while_a_toggle_holds_the_lock(
    tmp_path: Path,
) -> None:
    """F2: ``start()`` mutates the writer under the same lock a toggle and a shutdown take."""
    controller, _, _ = controller_at(tmp_path)
    asyncio.run(controller.set_enabled(True))
    writer = controller._writer
    assert writer is not None
    finished = threading.Event()

    def start() -> None:
        controller._start_sync()
        finished.set()

    # A toggle or a shutdown is in flight. Without the lock, this thread would stop the writer
    # and install its own, which is the two-writers-on-one-log interleaving F32 removes.
    with controller._toggle:
        thread = threading.Thread(target=start, daemon=True)
        thread.start()
        assert not finished.wait(0.3), "start() touched the writer while the lock was held"
        assert controller._writer is writer
    thread.join(5)
    assert finished.is_set(), "start() never resumed after the lock was released"
    assert controller._writer is writer, "a second start() opened another writer on one log"
    assert controller.collector.enabled is True
    assert controller.shutdown() is True


def test_a_start_that_succeeds_clears_the_error_the_last_one_left(tmp_path: Path) -> None:
    """F4: ``on`` must not carry the code of a failure this start has just made good."""
    controller, _, _ = controller_at(tmp_path)
    asyncio.run(controller.set_enabled(True))
    controller._error = "stop_timeout"  # what a refused start or a corrupt preference left behind
    assert controller.status().last_error_code == "stop_timeout"

    asyncio.run(controller.start())
    status = controller.status()
    assert (status.enabled_requested, status.enabled_effective, status.state) == (True, True, "on")
    assert status.last_error_code is None, "a healthy switch still reported the old failure"
    assert controller.shutdown() is True


def test_repeated_start_and_shutdown_are_harmless(tmp_path: Path) -> None:
    """The lifespan may run twice in a test process; a second start or stop must not fail."""
    controller, _, log = controller_at(tmp_path)
    asyncio.run(controller.start())
    asyncio.run(controller.start())
    assert controller.status().state == "off"
    assert controller.shutdown() is True
    assert controller.shutdown() is True
    asyncio.run(controller.start())
    assert controller.status().state == "off"
    assert not log.exists()  # nothing was collected, so no file was ever created


def test_a_short_write_is_finished_rather_than_installed_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that accepts one byte per call still ends up whole, never half a preference (F18).

    ``os.write`` may accept less than it was given. Trusting that return value would rename a
    truncated ``profiling.json`` into place, so the next start would report ``settings_corrupt``
    with the last good file already gone.
    """
    real_write = os.write
    calls = {"count": 0}

    def one_byte(fd: int, data: bytes | memoryview) -> int:
        calls["count"] += 1
        return real_write(fd, bytes(data)[:1])

    monkeypatch.setattr("ppma.bootstrap.profiling.os.write", one_byte)
    settings = tmp_path / "config" / "profiling.json"
    _write_settings(settings, revision=2, enabled=True)
    assert calls["count"] > 1  # the payload needed more than one call
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "revision": 2,
        "enabled": True,
    }

    target = tmp_path / "payload.bin"
    payload = b'{"a":1,"b":2}'
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        _write_all(fd, payload)
    finally:
        os.close(fd)
    assert target.read_bytes() == payload


def test_a_write_that_makes_no_progress_fails_instead_of_spinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``os.write`` returning 0 must end the loop with an error, not spin holding the lock (F28).

    A device that accepts nothing would otherwise loop forever inside the switch lock, and the
    GUI's enable/disable call would never answer. A zero (or negative) count is a failure like the
    writer's own, so the controller can report ``settings_unwritable`` and let the owner retry.
    """
    monkeypatch.setattr("ppma.bootstrap.profiling.os.write", lambda fd, data: 0)
    target = tmp_path / "payload.bin"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with pytest.raises(OSError, match="no progress"):
            _write_all(fd, b'{"a":1}')
    finally:
        os.close(fd)
    assert target.read_bytes() == b"", "nothing was claimed as written"


def test_a_second_start_keeps_the_one_writer_it_has(tmp_path: Path) -> None:
    """Two starts over an enabled preference share one writer, and its records still land (F17).

    Opening a second writer for the same log would leak a thread and a descriptor and strand
    whatever the first one still queued, so ``start`` reuses a live writer instead.
    """
    controller, _, log = controller_at(tmp_path)
    asyncio.run(controller.set_enabled(True))
    # Compared against the set this test inherited: other tests in the same process may still
    # hold a live writer, and their threads are not this controller's business.
    writers = _writer_threads()
    first = controller._writer
    assert first is not None
    asyncio.run(controller.start())
    asyncio.run(controller.start())
    assert controller._writer is first, "a live writer must be reused, not replaced"
    assert _writer_threads() == writers  # same thread, not two more
    with controller.profiler.trace("dispatch.run"):
        pass
    assert controller.shutdown() is True
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in records].count("trace_start") == 1


def test_shutdown_closes_open_traces_and_flushes_what_it_has(tmp_path: Path) -> None:
    """A process that stops mid-trace says so, and the records it did have reach the disk."""
    controller, _, log = controller_at(tmp_path)
    asyncio.run(controller.start())
    asyncio.run(controller.set_enabled(True))
    root = controller.profiler.trace("dispatch.run")
    root.__enter__()
    assert controller.shutdown() is True
    root.__exit__(None, None, None)
    records = [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    summaries = [record for record in records if record["event"] == "trace_summary"]
    assert len(summaries) == 1
    assert summaries[0]["status"] == "profiling_stopped"
    assert summaries[0]["partial"] is True
    assert controller.collector.enabled is False


# ---------------------------------------------------------------------- where it writes (§12)


def test_a_fake_install_writes_neither_the_real_config_nor_the_real_data_dir() -> None:
    """``--profile fake`` keeps nothing: its switch is as disposable as its store (§12)."""
    controller = _profiling(None, None, "fake")
    assert controller.settings_path.name == "profiling.json"
    assert DEFAULT_PATH not in controller.settings_path.parents
    assert DEFAULT_PATH not in controller.log_path.parents
    assert controller.log_path.name == "profile.jsonl"
    assert controller.log_path.parent.name == "logs"
    assert controller.settings_path.parent == controller.log_path.parent.parent
    assert controller.profiler.enabled is False


def test_a_fake_install_with_a_data_dir_still_keeps_its_switch_throwaway(tmp_path: Path) -> None:
    """``--profile fake`` with ``--data-dir`` must not read or rewrite the owner's real switch.

    A fake app's preference belongs with its store: the owner's ``~/.config/ppma/profiling.json``
    says what the *real* install collects, and a test run may neither inherit nor change it.
    """
    controller = _profiling(None, DataDir(tmp_path / "data"), "fake")
    assert controller.settings_path == tmp_path / "data" / "profiling.json"
    assert DEFAULT_PATH not in controller.settings_path.parents
    assert controller.log_path == tmp_path / "data" / "logs" / "profile.jsonl"


def test_a_fake_install_ignores_an_explicit_engine_settings_path(tmp_path: Path) -> None:
    """An explicit engines path says where the engines live, not where the switch lives (F22).

    ``--engines``/``engine_settings_path`` points at the owner's real ``engines.json``. A fake
    app that derived its switch from it would read the owner's real preference and, worse, write
    it back on the first toggle, changing what the real install collects after the test run.
    """
    engines = tmp_path / "config" / "engines.json"
    controller = _profiling(engines, None, "fake")
    assert controller.settings_path.name == "profiling.json"
    assert controller.settings_path.parent != engines.parent
    assert DEFAULT_PATH not in controller.settings_path.parents
    # And the throwaway switch it does use is removed with the scratch space.
    assert controller.settings_path.parent == controller.log_path.parent.parent


def test_the_preference_sits_beside_the_engine_settings_and_the_log_in_the_data_dir(
    tmp_path: Path,
) -> None:
    """An engine-configuration update never rewrites the profiler switch (§12)."""
    engines = tmp_path / "config" / "engines.json"
    controller = _profiling(engines, DataDir(tmp_path / "data"), "default")
    assert controller.settings_path == engines.with_name("profiling.json")
    assert controller.log_path == tmp_path / "data" / "logs" / "profile.jsonl"


def test_one_unserializable_record_does_not_stop_the_writer(tmp_path: Path) -> None:
    """PR #1667 F9: a record the encoder refuses is dropped and counted, not a dead sink.

    The records are built by this project, so an unserializable one is a data fault: degrading
    the writer for the rest of the process would stop every later diagnostic for one bad line.
    The loss is still counted, so ``stop`` reports an incomplete log rather than a clean flush.
    """
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, flush_records=1, flush_seconds=0.01)
    writer.start()
    assert writer.submit({"schema_version": 1, "event": "span_end", "bad": object()}) is True
    assert writer.submit({"schema_version": 1, "event": "trace_summary", "spans": 0}) is True
    assert writer.stop(timeout=5.0) is False
    assert writer.state == "stopped"  # a data fault is not a failing disk
    assert writer.last_error_code is None
    assert writer.dropped_records == 1
    assert writer.written_records == 1
    lines = log.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["trace_summary"]


def test_a_full_queue_cannot_hold_shutdown_past_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #1667 F12: one deadline, and the owner thread still closes the file it opened.

    The sentinel used to be enqueued with a timeout and then joined with the same timeout, so a
    full queue could wait about twice the bound; when the sentinel never fit, the thread kept
    polling and its descriptor stayed open. The closing flag ends it anyway.
    """
    log = tmp_path / "logs" / "profile.jsonl"
    writer = ProfileWriter(log, capacity=1, flush_records=1, flush_seconds=0.01)
    entered, release = threading.Event(), threading.Event()
    real_write = os.write

    def blocked_write(fd: int, data: object) -> int:
        entered.set()
        release.wait(timeout=5.0)
        return real_write(fd, data)  # type: ignore[arg-type]

    writer.start()
    monkeypatch.setattr(os, "write", blocked_write)
    try:
        assert writer.submit({"schema_version": 1, "event": "span_end"}) is True
        assert entered.wait(timeout=5.0), "the writer never reached its first write"
        # The owner thread holds one record in a one-slot queue; the next cannot be queued.
        assert writer.submit({"schema_version": 1, "event": "span_end"}) is True
        assert writer.submit({"schema_version": 1, "event": "span_end"}) is False
        started = time.monotonic()
        assert writer.stop(timeout=0.2) is False
        assert time.monotonic() - started < 1.0  # one deadline, not one per step (§11)
    finally:
        monkeypatch.setattr(os, "write", real_write)
        release.set()
    deadline = time.monotonic() + 5.0
    while writer.running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert writer.running is False
    assert writer.state == "stopped"
    # The thread closed its own descriptor; a stopped writer accepts nothing more.
    assert writer.submit({"schema_version": 1, "event": "span_end"}) is False


@pytest.mark.anyio
async def test_a_profiler_that_fails_to_close_does_not_strand_the_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A profiler teardown that raises must not skip ``Runtime.stop`` (F23).

    The cleanups run in a chain because each one must happen; without its own guard a failure in
    the profiler would skip the Runtime, leaving lanes running after the server had gone.
    """
    order: list[str] = []
    made: list[ProfilingController] = []
    real_profiling = bootstrap_module._profiling
    real_shutdown = ProfilingController.shutdown
    real_stop = Runtime.stop

    def capture(*args: object, **kwargs: object) -> ProfilingController:
        controller = real_profiling(*args, **kwargs)  # type: ignore[arg-type]
        made.append(controller)
        return controller

    def failing_shutdown(self: ProfilingController) -> bool:
        raise OSError("the log could not be closed")

    async def runtime_stop(self: Runtime) -> None:
        order.append("stop")
        await real_stop(self)

    monkeypatch.setattr(bootstrap_module, "_profiling", capture)
    monkeypatch.setattr(ProfilingController, "shutdown", failing_shutdown)
    monkeypatch.setattr(Runtime, "stop", runtime_stop)

    app = bootstrap_module.build("fake", auth="dev")
    (controller,) = made
    try:
        with pytest.raises(OSError, match="could not be closed"):
            async with app.router.lifespan_context(app):
                pass
        assert order == ["stop"], "the Runtime stopped even though the profiler failed"
    finally:
        real_shutdown(controller)  # the scratch directory is not left behind


@pytest.mark.anyio
async def test_profiling_starts_before_the_runtime_and_cleans_its_scratch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #1667 F13/F10: recovery is collectable, and a directory-less build leaves nothing.

    ``Runtime.start`` re-queues owed work and resumes dispatches; starting collection after it
    left exactly those recovery runs unobserved. And the throwaway directory a build without a
    data directory makes for its switch is removed when the app closes.
    """
    order: list[str] = []
    made: list[ProfilingController] = []
    real_profiling = bootstrap_module._profiling
    real_profiling_start = ProfilingController.start
    real_runtime_start = Runtime.start

    def capture(*args: object, **kwargs: object) -> ProfilingController:
        controller = real_profiling(*args, **kwargs)  # type: ignore[arg-type]
        made.append(controller)
        return controller

    async def profiling_start(self: ProfilingController) -> None:
        order.append("profiling")
        await real_profiling_start(self)

    async def runtime_start(self: Runtime) -> None:
        order.append("runtime")
        await real_runtime_start(self)

    monkeypatch.setattr(bootstrap_module, "_profiling", capture)
    monkeypatch.setattr(ProfilingController, "start", profiling_start)
    monkeypatch.setattr(Runtime, "start", runtime_start)

    app = bootstrap_module.build("fake", auth="dev")
    assert len(made) == 1
    scratch = made[0].settings_path.parent
    assert scratch.name.startswith("ppma-profiling-")
    async with app.router.lifespan_context(app):
        pass
    assert order[:2] == ["profiling", "runtime"]
    assert scratch.exists() is False
