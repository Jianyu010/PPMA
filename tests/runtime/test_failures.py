"""Trigger-failure handling: transient retry, permanent record, timer failed (PPMA#109).

These wire the real Core + Runtime over fake adapters and in-memory stores, so a failing handler is
classified exactly as in production: a ``TransientInferenceError`` is retried in the lane, and any
other failure is recorded through ``epistemic.commit`` (never a silent drop).
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import EpistemicCore
from ppma.core.deliberation import Deliberation
from ppma.core.gate import Gate
from ppma.core.observations import Observer
from ppma.core.triggers import TimerTrigger
from ppma.core.views import Views
from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.hyper_agent.ports import (
    GenerateRequest,
    Generation,
    ModelProvenance,
    PermanentInferenceError,
    TransientInferenceError,
    Usage,
)
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.tap import CursorPool, DemoTap
from ppma.runtime.ingress.router import Router
from ppma.runtime.lanes import LaneItem, RetryPolicy
from ppma.runtime.service import Runtime
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.runtime.timers.scheduler import MAX_TRANSIENT_REFIRES
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.converse import ConverseDelta, ConverseError, ConverseRequest
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers

_NOW = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


class FlakyGenerator:
    """Fails ``failures`` times with ``error``, then returns a fixed reply."""

    def __init__(self, *, failures: int, error: Exception) -> None:
        self.calls = 0
        self._failures = failures
        self._error = error

    async def generate(self, request: GenerateRequest) -> Generation:
        self.calls += 1
        if self.calls <= self._failures:
            raise self._error
        return Generation(
            text="fake: ok",
            usage=Usage(),
            provenance=ModelProvenance(adapter="flaky", model="flaky", at=_NOW),
        )

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        raise NotImplementedError


class StreamThenFailGenerator:
    """Streams one chunk, then raises a transient failure (PPMA#140)."""

    def __init__(self) -> None:
        self.streams = 0

    async def generate(self, request: GenerateRequest) -> Generation:
        raise AssertionError("converse must stream under the interactive profile")

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        self.streams += 1
        return _prefix_then_fail()


async def _prefix_then_fail() -> AsyncIterator[str]:
    yield "partial "
    raise TransientInferenceError("stream dropped")


def _build(
    tmp_path: Path,
    *,
    generator: FlakyGenerator | None = None,
    observer: Observer | None = None,
    with_state: bool = False,
    sleep: Sleeper = default_sleep,
    retry_sleep: Sleeper = default_sleep,
    activity: DemoActivity | None = None,
) -> tuple[Runtime, InMemoryStateStore, Views]:
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state, observe=observer)
    gate = Gate(state)
    deliberation = Deliberation(generator or FakeGenerator(), state, gate)
    core = EpistemicCore(deliberation, gate, FixedCalibrator(), committer)
    runtime = Runtime(
        core,
        Router(FakeDecider()),
        ledger,
        FakeHarness(),
        Sandbox(tmp_path),
        state=state if with_state else None,
        retry=RetryPolicy(base_delay=0.0),
        sleep=sleep,
        retry_sleep=retry_sleep,
        activity=activity,
    )
    return runtime, state, Views(state)


def _batch(space: str, type_: str, payload: dict[str, object]) -> MessageBatch:
    return MessageBatch(messages=[helpers.event(space, type_, payload=payload)])


@pytest.mark.anyio
async def test_transient_failure_is_retried_until_exactly_one_decision(tmp_path: Path) -> None:
    generator = FlakyGenerator(failures=2, error=TransientInferenceError("429 rate limited"))
    runtime, state, _ = _build(tmp_path, generator=generator)
    await runtime.start()
    try:
        await runtime.doorbell.ingest("s1", _batch("s1", "user.request", {"text": "remind me"}))
        with anyio.fail_after(5.0):
            while len(await state.list("s1", prefix="decisions/")) < 1:
                await anyio.sleep(0.01)
            await anyio.sleep(0.05)
        assert len(await state.list("s1", prefix="decisions/")) == 1
        assert generator.calls == 3
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_transient_retry_uses_wall_time_not_the_domain_clock(tmp_path: Path) -> None:
    retry_delays: list[float] = []

    async def frozen_domain_sleep(seconds: float) -> None:
        await asyncio.Event().wait()

    async def fast_retry_sleep(seconds: float) -> None:
        retry_delays.append(seconds)

    generator = FlakyGenerator(failures=1, error=TransientInferenceError("429 rate limited"))
    runtime, state, _ = _build(
        tmp_path,
        generator=generator,
        sleep=frozen_domain_sleep,
        retry_sleep=fast_retry_sleep,
    )
    await runtime.start()
    try:
        await runtime.doorbell.ingest("s1", _batch("s1", "user.request", {"text": "remind me"}))
        with anyio.fail_after(5.0):
            while len(await state.list("s1", prefix="decisions/")) < 1:
                await anyio.sleep(0.01)
        assert generator.calls == 2
        assert retry_delays == [0.0]
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_demo_status_reports_a_lane_waiting_to_retry(tmp_path: Path) -> None:
    # PPMA#202: between attempts no activity is current, so without the board's retry set the
    # status would read idle while the interactive lane is parked on its backoff.
    release = asyncio.Event()

    async def hold(seconds: float) -> None:
        await release.wait()

    board = DemoActivity(sim_clock=lambda: _NOW, wall_clock=lambda: _NOW, state=None)
    generator = FlakyGenerator(failures=1, error=TransientInferenceError("429 rate limited"))
    runtime, _, _ = _build(tmp_path, generator=generator, retry_sleep=hold, activity=board)
    await runtime.start()
    try:
        await runtime.doorbell.ingest("s1", _batch("s1", "user.request", {"text": "remind me"}))
        with anyio.fail_after(5.0):
            while (await board.snapshot("s1"))["state"] != "waiting":
                await anyio.sleep(0.01)

        waiting = await board.snapshot("s1")
        retries = [wait for wait in waiting["waiting_for"] if wait["kind"] == "retry"]
        assert len(retries) == 1
        assert retries[0]["lane"] == "interactive"
        assert retries[0]["summary"].endswith("TransientInferenceError")

        release.set()
        with anyio.fail_after(5.0):
            while any(
                wait["kind"] == "retry" for wait in (await board.snapshot("s1"))["waiting_for"]
            ):
                await anyio.sleep(0.01)
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_converse_does_not_retry_after_a_delta_was_forwarded(tmp_path: Path) -> None:
    generator = StreamThenFailGenerator()
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    gate = Gate(state)
    core = EpistemicCore(Deliberation(generator, state, gate), gate, FixedCalibrator(), committer)
    runtime = Runtime(
        core,
        Router(FakeDecider()),
        ledger,
        FakeHarness(),
        Sandbox(tmp_path),
        retry=RetryPolicy(base_delay=0.0),
    )
    await runtime.start()
    try:
        frames = [
            frame async for frame in runtime.converse("s1", ConverseRequest(app="notes", text="hi"))
        ]
        deltas = [frame for frame in frames if isinstance(frame, ConverseDelta)]
        assert "".join(delta.text for delta in deltas) == "partial "
        assert generator.streams == 1
        assert isinstance(frames[-1], ConverseError)
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_permanent_failure_is_visible_in_the_ledger_and_in_explain(tmp_path: Path) -> None:
    tap = DemoTap(CursorPool())
    generator = FlakyGenerator(failures=1, error=PermanentInferenceError("malformed JSON"))
    runtime, _, views = _build(tmp_path, generator=generator, observer=tap.observe)
    await runtime.start()
    try:
        message = helpers.event("s1", "user.request", payload={"text": "remind me"})
        await runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        failure = await _wait_for_entry(tap, "s1", "failure")
        assert failure["trigger"] == message.id
        assert "PermanentInferenceError: malformed JSON" in str(failure["reason"])

        explanation = await views.explanation("s1", str(failure["decision_id"]))
        assert explanation is not None
        assert explanation.rationale.startswith(f"could not decide on {message.id} because ")
        assert explanation.basis[0].kind == "failure"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_permanent_timer_failure_marks_the_timer_failed(tmp_path: Path) -> None:
    runtime, state, views = _build(tmp_path, with_state=True)
    key = "scheduler/timers/t1"
    await state.commit(
        "s1",
        (
            StateChange(
                key=key,
                value={
                    "timer_id": "t1",
                    "due_at": (_NOW + timedelta(hours=1)).isoformat(),
                    "status": "pending",
                    "payload": {"kind": "hub_action", "hub_id": "h1"},
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "hub_action", "timer_key": key, "timer_version": 1}
    )
    await runtime._record_failure(
        LaneItem(trigger=trigger), PermanentInferenceError("bad output"), transient=False
    )
    record = await state.get("s1", key)
    assert record is not None
    assert record.value["status"] == "failed"
    assert record.value["failure"] == "PermanentInferenceError: bad output"
    decisions = await state.list("s1", prefix="decisions/")
    assert len(decisions) == 1
    explanation = await views.explanation("s1", decisions[0].key.removeprefix("decisions/"))
    assert explanation is not None
    assert explanation.rationale == (
        "could not decide on timer:t1 because PermanentInferenceError: bad output"
    )


async def _wait_for_entry(tap: DemoTap, space: str, kind: str) -> dict[str, object]:
    with anyio.fail_after(5.0):
        while True:
            _, entries = tap.snapshot(space, after=0, limit=1000)
            found = next((entry for entry in entries if entry["kind"] == kind), None)
            if found is not None:
                return found
            await anyio.sleep(0.01)


async def _pending_timer(state: Any, key: str) -> int:
    await state.commit(
        "s1",
        (
            StateChange(
                key=key,
                value={
                    "timer_id": "t1",
                    "due_at": (_NOW + timedelta(hours=1)).isoformat(),
                    "status": "pending",
                    "payload": {"kind": "hub_action", "hub_id": "h1"},
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    record = await state.get("s1", key)
    assert record is not None
    return int(record.version)


@pytest.mark.anyio
async def test_transient_timer_failures_stop_re_arming_after_the_cap(tmp_path: Path) -> None:
    # Review P1 on #140: a timer whose handler keeps failing transiently must not re-fire without
    # bound (each demo clock move would otherwise wake it again and again). After the cap the
    # failure is recorded as permanent and the timer is marked failed, visibly.
    runtime, state, _ = _build(tmp_path, with_state=True)
    key = "scheduler/timers/t1"
    version = await _pending_timer(state, key)
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "hub_action", "timer_key": key, "timer_version": version}
    )
    for _ in range(MAX_TRANSIENT_REFIRES):
        await runtime._record_failure(
            LaneItem(trigger=trigger), TransientInferenceError("429"), transient=True
        )
        record = await state.get("s1", key)
        assert record is not None
        assert record.value["status"] == "pending"
    await runtime._record_failure(
        LaneItem(trigger=trigger), TransientInferenceError("429"), transient=True
    )
    record = await state.get("s1", key)
    assert record is not None
    assert record.value["status"] == "failed"
    assert "gave up after" in record.value["failure"]


@pytest.mark.anyio
async def test_a_failure_never_marks_a_timer_rescheduled_meanwhile(tmp_path: Path) -> None:
    # Review P2 on #140: only the timer version that fired may be marked failed.
    runtime, state, _ = _build(tmp_path, with_state=True)
    key = "scheduler/timers/t1"
    fired = await _pending_timer(state, key)
    await _pending_timer(state, key)  # rescheduled: a newer version of the same key
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "hub_action", "timer_key": key, "timer_version": fired}
    )
    await runtime._record_failure(
        LaneItem(trigger=trigger), PermanentInferenceError("bad output"), transient=False
    )
    record = await state.get("s1", key)
    assert record is not None
    assert record.value["status"] == "pending"
