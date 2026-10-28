"""The Missions stage tree a mission run reports to the internal profiler (#1530 §7).

A recording profiler stands in for the collector and mirrors its one structural rule: a trace
opened while another *collected* trace is live is nested, not a root. That is what lets these tests
tell a real root from an accidentally inherited one, and assert the tree the Host sees — delivery
→ submit → control and attempt, each finite and linked to its cause.

The last tests hold the profiler to its contract: only fixed span names, the Missions component and
bounded counters — never a prompt, a workspace path, an answer or an exception message.
"""

import asyncio
import itertools
import logging
import time
from collections.abc import Awaitable, Callable
from contextvars import Token
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from ppma.common import mission_protocol as wire
from ppma.common.profiling import (
    NO_PROFILING,
    NULL_SCOPE,
    SPAN_NAMES,
    Component,
    ProfileScope,
    ProfilingWiring,
    TraceLink,
    TraceScope,
    UsageObservation,
    UsageSource,
    UsageStatus,
)
from ppma.common.trace import PROFILE_CONTEXT, ActiveProfile
from ppma.hyper_agent.ports.harness import Budget, DispatchEnvelope, DispatchOutcome, DispatchResult
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions import worker as worker_module
from ppma.missions.execution import StopDisposition, StopRequest, confirm_stop
from ppma.missions.executor import MissionExecutor
from ppma.missions.inbox import MissionProtocolInbox
from ppma.missions.protocol import project_control, project_snapshot
from ppma.missions.proxy import MissionProxy
from ppma.missions.sandbox import Sandbox
from ppma.missions.task_manager import (
    ControlResultKind,
    ExecutionBinding,
    TaskControlResult,
    TaskManager,
    TaskSnapshot,
)
from ppma.missions.worker import run_dispatch
from tests.missions.test_protocol_inbox import ATTEMPT, DISPATCH, MESSAGE, RESULT, TASK
from tests.missions.test_protocol_inbox import _control as host_control
from tests.missions.test_protocol_inbox import _snapshot as host_snapshot
from tests.missions.test_task_manager import FakeExecution
from tests.missions.test_worker import StubHarness, _envelope, _result

NOW = datetime(2026, 10, 23, tzinfo=UTC)
PROMPT_SENTINEL = "prompt-sentinel-9f3c2a"
"""Text that stands in for a prompt, a path or an answer: no record may ever contain it."""


@dataclass(slots=True)
class SpanRecord:
    """One span the profiled code asked for, with the tree position the profiler gave it."""

    name: str
    component: Component
    attempt: int | None
    trace_id: str
    span_id: str
    parent_span_id: str | None
    closed: bool = False
    error: type[BaseException] | None = None
    """The exception class the span closed with, when it closed as an error."""


@dataclass(slots=True)
class TraceRecord:
    """One trace the profiled code opened: its kind, its cause, and whether it was a root."""

    kind: str
    root: bool
    linked: TraceLink | None
    trigger_token: str | None
    trace_id: str | None
    closed: bool = False
    recovered: bool = False
    trigger_kind: str | None = None
    cause_count: int | None = None


class _Scope:
    """Restore the recorded context exactly as the collector would on leaving a scope."""

    __slots__ = ("_live", "_record", "_token")

    def __init__(
        self, record: SpanRecord | TraceRecord | None, token: Token[ActiveProfile | None] | None
    ) -> None:
        self._record = record
        self._token = token
        self._live: set[str] | None = None

    def __enter__(self) -> "_Scope":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: object | None,
    ) -> Literal[False]:
        if isinstance(self._record, TraceRecord) and self._live is not None:
            self._live.discard(str(self._record.trace_id))
        if self._record is not None:
            self._record.closed = True
        if isinstance(self._record, SpanRecord):
            # The collector records the closing exception's class, never its text.
            self._record.error = kind
        if self._token is not None:
            PROFILE_CONTEXT.reset(self._token)
        # Like the collector, a diagnostic scope never swallows a business exception.
        return False


class RecordingProfiler:
    """A ``Profiler`` that records the shape of what it was asked to time, and nothing else."""

    def __init__(self) -> None:
        self.spans: list[SpanRecord] = []
        self.traces: list[TraceRecord] = []
        self.usage: list[UsageObservation] = []
        self.usage_spans: list[str | None] = []
        """The span each atom was recorded under: an atom belongs to the stage that spent it."""
        self.undeclared_names: list[str] = []
        self._ids = itertools.count(1)
        self._live: set[str] = set()

    # ---------------------------------------------------------------- the Profiler port

    @property
    def enabled(self) -> bool:
        return True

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
        context = PROFILE_CONTEXT.get()
        nested = context is not None and context.trace_id in self._live
        record = TraceRecord(
            kind=kind,
            root=not nested,
            linked=linked,
            trigger_token=trigger_token,
            trigger_kind=trigger_kind,
            cause_count=cause_count,
            trace_id=None if nested else f"trace-{next(self._ids)}",
            recovered=recovered,
        )
        self.traces.append(record)
        if nested:
            # The collector folds a second root into the live one and records nothing new.
            return NULL_SCOPE  # type: ignore[return-value]  # a nested trace adds no record
        trace_id = str(record.trace_id)
        self._live.add(trace_id)
        token = PROFILE_CONTEXT.set(ActiveProfile(trace_id=trace_id))
        scope = _Scope(record, token)
        scope._live = self._live
        return scope  # type: ignore[return-value]  # structurally a TraceScope

    def span(self, name: str, *, component: Component, attempt: int | None = None) -> ProfileScope:
        if name not in SPAN_NAMES:
            self.undeclared_names.append(name)
            return NULL_SCOPE
        context = PROFILE_CONTEXT.get()
        if context is None or context.trace_id not in self._live:
            return NULL_SCOPE
        span_id = f"span-{next(self._ids)}"
        self.spans.append(
            SpanRecord(
                name=name,
                component=component,
                attempt=attempt,
                trace_id=context.trace_id,
                span_id=span_id,
                parent_span_id=context.span_id,
            )
        )
        token = PROFILE_CONTEXT.set(
            ActiveProfile(
                trace_id=context.trace_id,
                span_id=span_id,
                parent_span_id=context.span_id,
                trigger_token=context.trigger_token,
            )
        )
        return _Scope(self.spans[-1], token)

    def capture(self) -> TraceLink | None:
        context = PROFILE_CONTEXT.get()
        if context is None or context.trace_id not in self._live:
            return None
        return TraceLink(
            trace_id=context.trace_id,
            span_id=context.span_id,
            trigger_token=context.trigger_token,
        )

    def attach(self, link: TraceLink | None) -> ProfileScope:
        if link is None or link.trace_id not in self._live:
            return NULL_SCOPE
        token = PROFILE_CONTEXT.set(
            ActiveProfile(
                trace_id=link.trace_id, span_id=link.span_id, trigger_token=link.trigger_token
            )
        )
        return _Scope(None, token)

    def enqueue(self) -> None:
        return None

    def adopt(self, handle: object | None = None) -> ProfileScope:
        return NULL_SCOPE

    def observe_usage(self, observation: UsageObservation) -> None:
        context = PROFILE_CONTEXT.get()
        self.usage_spans.append(None if context is None else context.span_id)
        self.usage.append(observation)

    # ---------------------------------------------------------------- helpers for assertions

    @property
    def span_names(self) -> list[str]:
        return [span.name for span in self.spans]

    def one(self, name: str) -> SpanRecord:
        matches = [span for span in self.spans if span.name == name]
        assert len(matches) == 1, f"expected exactly one {name} span, recorded {len(matches)}"
        return matches[0]

    def root(self, kind: str) -> TraceRecord:
        matches = [trace for trace in self.traces if trace.kind == kind]
        assert len(matches) == 1, f"expected exactly one {kind} trace, recorded {len(matches)}"
        return matches[0]


def _wiring(
    profiler: RecordingProfiler, *, usage_source: UsageSource = UsageSource.ADAPTER_AGGREGATE
) -> ProfilingWiring:
    return ProfilingWiring(
        profiler=profiler, usage_source=usage_source, engine_kind="claude-code", role="main"
    )


def _snapshot_resolver(
    snapshot: TaskSnapshot,
) -> Callable[[wire.CoreToMission], Awaitable[TaskSnapshot]]:
    async def resolve(message: wire.CoreToMission) -> TaskSnapshot:
        return snapshot

    return resolve


def _envelope_resolver(
    envelope: DispatchEnvelope,
) -> Callable[[wire.CoreToMission], Awaitable[DispatchEnvelope]]:
    async def resolve(message: wire.CoreToMission) -> DispatchEnvelope:
        return envelope

    return resolve


def _content_resolver(text: str) -> Callable[[wire.CoreToMission], Awaitable[str]]:
    async def resolve(message: wire.CoreToMission) -> str:
        return text

    return resolve


def _start_snapshot() -> TaskSnapshot:
    """The committed snapshot a START control expects: runnable, bound to the control."""
    return project_snapshot(
        host_snapshot(execution=wire.ExecutionCondition.STARTING),
        binding_owner_epoch=1,
        retained_attempts=(),
        pending_start_control_id="control",
    )


def _start_inbox(
    proxy: MissionProxy,
    profiler: RecordingProfiler,
    tmp_path: Path,
) -> MissionProtocolInbox:
    """The real inbox over real projections, with the Host's envelope for the START control."""
    return MissionProtocolInbox(
        proxy,
        snapshot=_snapshot_resolver(_start_snapshot()),
        envelope=_envelope_resolver(
            _envelope(tmp_path, dispatch_id=DISPATCH, goal=PROMPT_SENTINEL)
        ),
        content=_content_resolver(f"event:{PROMPT_SENTINEL}"),
        profiling=_wiring(profiler),
    )


def test_a_mission_run_reports_delivery_submit_control_and_attempt_as_a_tree(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        profiler = RecordingProfiler()
        wiring = _wiring(profiler)
        done = asyncio.Event()
        proposals: list[tuple[ExecutionBinding, DispatchResult]] = []
        results: list[TaskControlResult] = []

        async def result_sink(binding: ExecutionBinding, result: DispatchResult) -> None:
            proposals.append((binding, result))

        async def report(result: TaskControlResult) -> None:
            results.append(result)

        harness = StubHarness(
            _result(
                DISPATCH,
                usage=Usage(
                    input_tokens=1200,
                    output_tokens=300,
                    cost_usd=0.02,
                    cost_known=True,
                    cache_read_tokens=100,
                    cache_write_tokens=20,
                ),
            )
        )
        execution = MissionExecutor(harness, result_sink, on_finished=done.set, profiling=wiring)
        manager = TaskManager(execution, report=report, profiling=wiring)
        proxy = MissionProxy(manager, profiling=wiring)
        inbox = _start_inbox(proxy, profiler, tmp_path)

        # The Host opens its delivery trace. Missions must hang its delivery spans under it and
        # open its own finite roots underneath, linked, never inheriting the delivery.
        with profiler.trace("mission_host.delivery"):
            receipt = await inbox.deliver(host_control(wire.ControlOperation.START))
        await asyncio.wait_for(done.wait(), timeout=5)
        await proxy.drain()

        assert receipt.status is wire.DeliveryStatus.RECEIVED
        assert [result.kind for result in results] == [ControlResultKind.APPLIED]
        assert [binding.dispatch_id for binding, _ in proposals] == [DISPATCH]

        # Both roots are real roots: the inherited delivery context was cleared before they opened.
        control = profiler.root("missions.control")
        attempt = profiler.root("missions.execution")
        assert control.root
        assert attempt.root
        inbox_span = profiler.one("missions.inbox.deliver")
        submit = profiler.one("missions.proxy.submit")
        assert control.linked is not None
        assert control.linked.span_id == submit.span_id
        assert control.linked.trace_id == submit.trace_id
        assert attempt.linked is not None
        assert attempt.linked.trace_id == control.trace_id
        assert attempt.linked.span_id is None

        # The delivery hop nests the submission it caused; the attempt nests its own stages.
        assert control.trace_id != inbox_span.trace_id
        assert submit.trace_id == inbox_span.trace_id
        assert submit.parent_span_id == inbox_span.span_id
        assert set(profiler.span_names) == {
            "missions.inbox.deliver",
            "missions.proxy.submit",
            "missions.harness",
            "missions.artifact_check",
            "missions.stage",
            "missions.result_submit",
        }
        assert {span.component for span in profiler.spans} == {Component.MISSIONS}
        assert {span.attempt for span in profiler.spans} == {None}
        for name in ("missions.harness", "missions.artifact_check", "missions.stage"):
            stage = profiler.one(name)
            assert stage.trace_id == attempt.trace_id
            assert stage.parent_span_id is None
        assert profiler.one("missions.result_submit").trace_id == attempt.trace_id
        assert all(span.closed for span in profiler.spans)
        assert all(trace.closed for trace in profiler.traces)

        # One atom for the whole run's aggregate: no breakdown, no running tally, no inflation.
        (observation,) = profiler.usage
        assert observation.source is UsageSource.EXTERNAL_AGGREGATE
        assert observation.status is UsageStatus.REPORTED
        assert observation.engine_internal_breakdown is False
        assert observation.calls == 1
        assert (observation.input_tokens, observation.output_tokens) == (1200, 300)
        assert (observation.cache_read_tokens, observation.cache_write_tokens) == (100, 20)
        assert observation.cost_usd == pytest.approx(0.02)
        assert (observation.engine_kind, observation.role) == ("claude-code", "main")
        # F30: the atom belongs to the stage that spent it. The root span has no span_end, so an
        # atom recorded after the harness span closed could never be attributed to it.
        assert profiler.usage_spans == [profiler.one("missions.harness").span_id]

        # Nothing the profiler holds names a prompt, a workspace or an answer.
        dumped = repr(profiler.spans) + repr(profiler.traces) + repr(profiler.usage)
        assert PROMPT_SENTINEL not in dumped
        assert str(tmp_path) not in dumped
        assert profiler.undeclared_names == []

    asyncio.run(run())


def test_input_delivery_reports_the_input_hop_inside_the_delivery(tmp_path: Path) -> None:
    async def run() -> None:
        profiler = RecordingProfiler()
        wiring = _wiring(profiler)
        results: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            results.append(result)

        execution = FakeExecution()
        manager = TaskManager(execution, report=report, input_injector=execution, profiling=wiring)
        proxy = MissionProxy(manager, profiling=wiring)
        snapshot = replace(
            project_snapshot(host_snapshot(), binding_owner_epoch=1, retained_attempts=()),
            can_inject=True,
        )
        inbox = MissionProtocolInbox(
            proxy,
            snapshot=_snapshot_resolver(snapshot),
            envelope=_envelope_resolver(_envelope(tmp_path, dispatch_id=DISPATCH)),
            content=_content_resolver(PROMPT_SENTINEL),
            profiling=wiring,
        )
        request = wire.CoreToMission(
            message_id=MESSAGE,
            space="me",
            task_id=TASK,
            task_revision=2,
            owner_epoch=1,
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            occurred_at=NOW,
            type="event.input",
            payload=wire.EventInputPayload(
                delivery_key="mission_inputs/task/event:event",
                routes=(wire.RouteRef(route_id="route", route_revision=1),),
                event_id=RESULT,
                ledger_seq=1,
            ),
        )
        with profiler.trace("mission_host.delivery"):
            receipt = await inbox.deliver(request)

        assert receipt.status is wire.DeliveryStatus.RECEIVED
        assert results == []
        assert len(execution.inputs) == 1
        assert profiler.span_names == ["missions.inbox.deliver", "missions.input"]
        inbox_span = profiler.one("missions.inbox.deliver")
        input_span = profiler.one("missions.input")
        assert input_span.component is Component.MISSIONS
        assert input_span.trace_id == inbox_span.trace_id
        assert input_span.parent_span_id == inbox_span.span_id
        assert all(span.closed for span in profiler.spans)
        assert profiler.usage == []
        assert PROMPT_SENTINEL not in repr(profiler.spans)

    asyncio.run(run())


def test_stop_confirmation_reports_one_span_inside_the_control_root() -> None:
    async def run() -> None:
        profiler = RecordingProfiler()
        wiring = _wiring(profiler)
        results: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            results.append(result)

        execution = FakeExecution()
        execution.stop_disposition = StopDisposition.CONFIRMED_STOPPED
        manager = TaskManager(execution, report=report, stop_max_inspections=1, profiling=wiring)
        manager.apply_snapshot(
            project_snapshot(
                host_snapshot(lifecycle=wire.TaskLifecycle.PAUSING),
                binding_owner_epoch=1,
                retained_attempts=(),
            )
        )
        proxy = MissionProxy(manager, profiling=wiring)
        await proxy.deliver_control(project_control(host_control(wire.ControlOperation.PAUSE)))
        await proxy.drain()

        assert [result.kind for result in results] == [ControlResultKind.STOPPED]
        control = profiler.root("missions.control")
        stop = profiler.one("missions.stop_confirm")
        assert stop.component is Component.MISSIONS
        assert stop.trace_id == control.trace_id
        assert stop.parent_span_id is None
        assert stop.closed
        assert control.closed
        assert len(execution.stops) == 1
        assert profiler.usage == []

    asyncio.run(run())


def test_sandbox_preparation_and_cleanup_report_one_span_each(tmp_path: Path) -> None:
    profiler = RecordingProfiler()
    sandbox = Sandbox(tmp_path, profiling=_wiring(profiler))
    with profiler.trace("missions.execution"):
        workspace = sandbox.reopen("dispatch-1")
        sandbox.remove("dispatch-1")

    assert workspace == tmp_path / "dispatch-1"
    assert profiler.span_names == ["missions.sandbox", "missions.sandbox"]
    assert {span.component for span in profiler.spans} == {Component.MISSIONS}
    assert all(span.closed for span in profiler.spans)
    assert profiler.usage == []


def test_a_dispatch_that_never_reaches_the_harness_reports_nothing(tmp_path: Path) -> None:
    async def run() -> None:
        profiler = RecordingProfiler()
        started: list[DispatchEnvelope] = []

        class Recording(StubHarness):
            async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
                started.append(envelope)
                return await super().run(envelope)

        usage = Usage(input_tokens=10, output_tokens=2, cost_usd=0.5, cost_known=True)
        harness = Recording(_result(DISPATCH, usage=usage))
        expired = _envelope(tmp_path, dispatch_id=DISPATCH, budget=Budget(max_wall_seconds=0))
        result = await run_dispatch(harness, expired, profiling=_wiring(profiler))

        # No span for work that did not happen, and no atom for a run that spent nothing (§8.3).
        assert result.outcome is DispatchOutcome.TIMED_OUT
        assert started == []
        assert profiler.spans == []
        assert profiler.traces == []
        assert profiler.usage == []

        # With the transport owning the atoms, a real run must not add a second one (§8.2).
        harness = Recording(_result(DISPATCH, usage=usage))
        with profiler.trace("missions.execution"):
            result = await run_dispatch(
                harness,
                _envelope(tmp_path, dispatch_id=DISPATCH),
                profiling=_wiring(profiler, usage_source=UsageSource.PROVIDER),
            )
        assert result.outcome is DispatchOutcome.COMPLETED
        assert profiler.span_names == [
            "missions.harness",
            "missions.artifact_check",
            "missions.stage",
        ]
        assert profiler.usage == []

    asyncio.run(run())


def test_reported_nothing_is_unknown_not_a_measured_zero(tmp_path: Path) -> None:
    async def run() -> None:
        profiler = RecordingProfiler()
        harness = StubHarness(_result(DISPATCH))
        with profiler.trace("missions.execution"):
            await run_dispatch(
                harness, _envelope(tmp_path, dispatch_id=DISPATCH), profiling=_wiring(profiler)
            )

        (observation,) = profiler.usage
        assert observation.status is UsageStatus.UNKNOWN
        assert observation.source is UsageSource.EXTERNAL_AGGREGATE
        assert observation.engine_internal_breakdown is False
        assert observation.cost_usd is None
        # PR #1667 F8: the default zeros must not ride along as if the harness reported them.
        assert (observation.input_tokens, observation.output_tokens) == (None, None)
        assert (observation.cache_read_tokens, observation.cache_write_tokens) == (None, None)

    asyncio.run(run())


def test_an_opaque_run_names_the_model_the_harness_reported(tmp_path: Path) -> None:
    """#1840: the atom says which model spent the tokens, not just how many were spent."""

    async def run() -> None:
        profiler = RecordingProfiler()
        harness = StubHarness(
            _result(
                DISPATCH,
                usage=Usage(input_tokens=40, output_tokens=10, cost_usd=0.01, cost_known=True),
                provenance=ModelProvenance(adapter="stub", model="a-real-model-name", at=NOW),
            )
        )
        with profiler.trace("missions.execution"):
            await run_dispatch(
                harness, _envelope(tmp_path, dispatch_id=DISPATCH), profiling=_wiring(profiler)
            )

        (observation,) = profiler.usage
        assert observation.model_label == "a-real-model-name"

    asyncio.run(run())


def test_a_harness_that_names_no_model_records_no_label(tmp_path: Path) -> None:
    """#1840: a blank model is no model named; the atom must not claim one exists."""

    async def run() -> None:
        profiler = RecordingProfiler()
        harness = StubHarness(
            _result(
                DISPATCH,
                usage=Usage(input_tokens=40, output_tokens=10, cost_usd=0.01, cost_known=True),
                provenance=ModelProvenance(adapter="stub", model="", at=NOW),
            )
        )
        with profiler.trace("missions.execution"):
            await run_dispatch(
                harness, _envelope(tmp_path, dispatch_id=DISPATCH), profiling=_wiring(profiler)
            )

        (observation,) = profiler.usage
        assert observation.model_label is None

    asyncio.run(run())


def test_a_harness_that_times_out_records_one_unknown_atom(tmp_path: Path) -> None:
    """F31: a run that used its whole budget may have spent tokens; a complete zero would lie."""

    async def run() -> None:
        profiler = RecordingProfiler()
        harness = StubHarness(_result(DISPATCH), delay=10.0)
        with profiler.trace("missions.execution"):
            result = await run_dispatch(
                harness,
                _envelope(tmp_path, dispatch_id=DISPATCH, budget=Budget(max_wall_seconds=1)),
                profiling=_wiring(profiler),
            )

        assert result.outcome is DispatchOutcome.TIMED_OUT
        (observation,) = profiler.usage
        # Unknown, not zero: the one call is counted, its numbers are not invented (§8.1, §8.3).
        assert observation.status is UsageStatus.UNKNOWN
        assert observation.source is UsageSource.EXTERNAL_AGGREGATE
        assert observation.calls == 1
        assert (observation.input_tokens, observation.output_tokens) == (None, None)
        assert observation.cost_usd is None
        # No result came back, so no model can be named rather than an empty one (#1840).
        assert observation.model_label is None
        # The atom names the stage that ran, and that stage closed as the error it was.
        harness_span = profiler.one("missions.harness")
        assert profiler.usage_spans == [harness_span.span_id]
        assert harness_span.error is TimeoutError

    asyncio.run(run())


def test_a_profiler_that_fails_while_recording_usage_does_not_fail_the_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1: the profiler is a passenger — a broken recorder must not become the outcome (§10)."""

    class ExplodingProfiler(RecordingProfiler):
        def observe_usage(self, observation: UsageObservation) -> None:
            raise RuntimeError("the collector is gone")

    noted: list[str] = []

    class RecordingFaultLine:
        def note(self) -> None:
            noted.append(worker_module.ATOM_FAULT_MESSAGE)

    monkeypatch.setattr(worker_module, "_atom_faults", RecordingFaultLine())

    async def run() -> None:
        envelope = _envelope(tmp_path, dispatch_id=DISPATCH)
        plain = await run_dispatch(StubHarness(_result(DISPATCH)), envelope)
        exploding = ExplodingProfiler()
        with exploding.trace("missions.execution"):
            profiled = await run_dispatch(
                StubHarness(_result(DISPATCH)), envelope, profiling=_wiring(exploding)
            )
        # The dispatch still completes, with the same proposal the unprofiled run produced.
        assert plain.outcome is DispatchOutcome.COMPLETED
        assert profiled.outcome is DispatchOutcome.COMPLETED
        assert (profiled.report, profiled.evidence, profiled.log) == (
            plain.report,
            plain.evidence,
            plain.log,
        )
        assert profiled.usage == plain.usage
        assert "collector" not in profiled.log  # the diagnosis stays in the profiler's log
        # The span still closes as the ok stage it was: the recorder failed, not the run.
        assert exploding.one("missions.harness").closed
        assert exploding.one("missions.harness").error is None
        # F3: the drop goes through the bounded fault line, not straight to the ordinary log.
        assert noted == [worker_module.ATOM_FAULT_MESSAGE]

        # And a timed-out run is still TIMED_OUT, not FAILED by the recorder's exception.
        timing = ExplodingProfiler()
        with timing.trace("missions.execution"):
            timed_out = await run_dispatch(
                StubHarness(_result(DISPATCH), delay=10.0),
                _envelope(tmp_path, dispatch_id=DISPATCH, budget=Budget(max_wall_seconds=1)),
                profiling=_wiring(timing),
            )
        assert timed_out.outcome is DispatchOutcome.TIMED_OUT
        assert len(noted) == 2  # one per lost atom, and the bound itself is tested below

    asyncio.run(run())


def test_a_failing_recorder_is_reported_once_a_minute_not_once_per_dispatch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F3: a recorder that fails on every dispatch must not add a line to the ordinary log each."""

    line = worker_module._FaultLine(worker_module.ATOM_FAULT_SECONDS)

    def written() -> list[str]:
        with caplog.at_level(logging.WARNING, logger="ppma.missions.worker"):
            line.note()
        return [record.getMessage() for record in caplog.records]

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ppma.missions.worker"):
        for _ in range(3):
            line.note()
    # Three failures inside one interval: one line, the other two counted and not written.
    assert [record.getMessage() for record in caplog.records] == [worker_module.ATOM_FAULT_MESSAGE]

    # Once the interval is over, the next line says how many it kept back meanwhile — and the
    # counter restarts, so the call right after it is counted again instead of re-reported.
    line._last = time.monotonic() - 2 * worker_module.ATOM_FAULT_SECONDS
    caplog.clear()
    assert written() == [f"{worker_module.ATOM_FAULT_MESSAGE} (2 more since the last line)"]
    caplog.clear()
    assert written() == []


def test_without_profiling_behaviour_results_and_exceptions_are_unchanged(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        # The disabled wiring behaves exactly as before: same control outcome, no records anywhere.
        results: list[TaskControlResult] = []

        async def report(result: TaskControlResult) -> None:
            results.append(result)

        execution = FakeExecution()
        execution.stop_disposition = StopDisposition.CONFIRMED_STOPPED
        manager = TaskManager(execution, report=report, stop_max_inspections=1)
        manager.apply_snapshot(
            project_snapshot(
                host_snapshot(lifecycle=wire.TaskLifecycle.PAUSING),
                binding_owner_epoch=1,
                retained_attempts=(),
            )
        )
        proxy = MissionProxy(manager)
        await proxy.deliver_control(project_control(host_control(wire.ControlOperation.PAUSE)))
        await proxy.drain()
        assert [result.kind for result in results] == [ControlResultKind.STOPPED]

        # A failing harness is still a FAILED proposal, never a swallowed exception, in both modes.
        failing = StubHarness(_result(DISPATCH), error=RuntimeError(PROMPT_SENTINEL))
        envelope = _envelope(tmp_path, dispatch_id=DISPATCH)
        plain = await run_dispatch(failing, envelope)
        profiler = RecordingProfiler()
        with profiler.trace("missions.execution"):
            profiled = await run_dispatch(failing, envelope, profiling=_wiring(profiler))
        assert plain.outcome is DispatchOutcome.FAILED
        assert profiled.outcome is DispatchOutcome.FAILED
        assert plain.log == profiled.log
        assert profiler.usage == []
        assert [span.closed for span in profiler.spans] == [True]
        assert PROMPT_SENTINEL in profiled.log  # the diagnosis stays in the proposal, not a span

        # A rejected stop request still raises through a live diagnostic span.
        request = StopRequest("control", DISPATCH, ATTEMPT)
        with (
            profiler.trace("missions.control"),
            pytest.raises(ValueError, match="stop confirmation limits"),
        ):
            await confirm_stop(FakeExecution(), request, timeout=0, profiler=profiler)
        assert profiler.one("missions.stop_confirm").closed
        with pytest.raises(ValueError, match="stop confirmation limits"):
            await confirm_stop(FakeExecution(), request, timeout=0)
        with pytest.raises(ValueError, match="invalid dispatch id"):
            Sandbox(tmp_path).reopen("../escape")

        # The OFF path is the stateless port itself, never a collector.
        assert NO_PROFILING.profiler.enabled is False
        assert NO_PROFILING.usage_source is UsageSource.ADAPTER_AGGREGATE

    asyncio.run(run())


def test_only_declared_names_and_bounded_values_reach_the_profiler(tmp_path: Path) -> None:
    """The profiler may only see the fixed vocabulary: names, components and bounded numbers."""

    async def run() -> None:
        profiler = RecordingProfiler()
        wiring = _wiring(profiler)

        done = asyncio.Event()

        async def result_sink(binding: ExecutionBinding, result: DispatchResult) -> None:
            return None

        async def report(result: TaskControlResult) -> None:
            return None

        harness = StubHarness(_result(DISPATCH, usage=Usage(cost_known=True)))
        manager = TaskManager(
            MissionExecutor(harness, result_sink, on_finished=done.set, profiling=wiring),
            report=report,
            stop_max_inspections=1,
            profiling=wiring,
        )
        manager.apply_snapshot(_start_snapshot())
        proxy = MissionProxy(manager, profiling=wiring)
        inbox = _start_inbox(proxy, profiler, tmp_path)
        with profiler.trace("mission_host.delivery"):
            await inbox.deliver(host_control(wire.ControlOperation.START))
        await asyncio.wait_for(done.wait(), timeout=5)
        await proxy.drain()

        recorded = {span.name for span in profiler.spans} | {
            trace.kind for trace in profiler.traces
        }
        assert recorded <= SPAN_NAMES
        assert profiler.undeclared_names == []
        for span in profiler.spans:
            assert span.attempt is None
            assert isinstance(span.component, Component)
        for trace in profiler.traces:
            # Missions never mints or forwards a token: only the Host's trigger owns one.
            assert trace.trigger_token is None
        dumped = repr(profiler.spans) + repr(profiler.traces) + repr(profiler.usage)
        assert PROMPT_SENTINEL not in dumped
        assert str(tmp_path) not in dumped

    asyncio.run(run())


def test_a_failed_or_timed_out_harness_closes_its_span_as_an_error(tmp_path: Path) -> None:
    """PT F14: the span encloses the harness, so its failure is visible in the profile too.

    Converting the failure inside the span closed it as an ok stage whose *proposal* said FAILED:
    every timed-out mission looked like a successful, if slow, stage. The class is recorded, and
    never the message, which can carry a prompt (#1530 §7).
    """

    async def run() -> None:
        profiler = RecordingProfiler()
        failing = StubHarness(_result(DISPATCH), error=RuntimeError(PROMPT_SENTINEL))
        with profiler.trace("missions.execution"):
            result = await run_dispatch(
                failing, _envelope(tmp_path, dispatch_id=DISPATCH), profiling=_wiring(profiler)
            )
        assert result.outcome is DispatchOutcome.FAILED
        stage = profiler.one("missions.harness")
        assert stage.closed
        assert stage.error is RuntimeError
        assert profiler.usage == []

        # A harness that outlives its budget is a timeout, recorded as the class that fired.
        slow = StubHarness(_result(DISPATCH), delay=5.0)
        timing = RecordingProfiler()
        with timing.trace("missions.execution"):
            timed = await run_dispatch(
                slow,
                _envelope(
                    tmp_path,
                    dispatch_id=DISPATCH,
                    deadline=datetime.now(UTC) + timedelta(seconds=0.3),
                ),
                profiling=_wiring(timing),
            )
        assert timed.outcome is DispatchOutcome.TIMED_OUT
        assert timing.one("missions.harness").error is TimeoutError

    asyncio.run(run())
