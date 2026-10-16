"""Trigger-failure handling: transient retry, permanent record, timer failed (PPMA#109).

These wire the real Core + Runtime over the fake agent and in-memory stores, so a failing handler
is classified exactly as in production: a ``TransientInferenceError`` raised by an ``ask`` is
retried in the lane (before the Core's first commit, plan §9.1), a permanent one is contained by
the Core and recorded through ``core.commit`` (never a silent drop), and a lane that gives up on
a committed timer marks that timer ``failed``.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.observations import Observer
from ppma.core.triggers import TimerTrigger
from ppma.core.views import Views
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import PermanentInferenceError, TransientInferenceError
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.tap import CursorPool, DemoTap
from ppma.runtime.lanes import LaneItem, RetryPolicy
from ppma.runtime.service import Runtime
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.runtime.timers.scheduler import MAX_TRANSIENT_REFIRES
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers

_NOW = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _flaky_extract(failures: int, error: Exception) -> list[Any]:
    """An ``ingest.extract`` script: ``failures`` errors, then the text-extracting answer."""
    return [error] * failures + [helpers.extract_text]


def _build(
    tmp_path: Path,
    *,
    agent: FakeAgent | None = None,
    observer: Observer | None = None,
    sleep: Sleeper = default_sleep,
    retry_sleep: Sleeper = default_sleep,
    activity: DemoActivity | None = None,
) -> tuple[Runtime, InMemoryStateStore, Views, FakeAgent]:
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state, observe=observer)
    fake = agent if agent is not None else helpers.fake_agent()
    wired = wire_core(
        committer,
        state,
        ledger,
        fake,
        calibrator=FixedCalibrator(),
        clock=helpers.utcnow,
        ids=new_ulid,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(tmp_path),
        state=state,
        recovery_spaces=(),
        retry=RetryPolicy(base_delay=0.0),
        sleep=sleep,
        retry_sleep=retry_sleep,
        activity=activity,
    )
    return runtime, state, wired.views, fake


def _batch(space: str, type_: str, payload: dict[str, object]) -> MessageBatch:
    return MessageBatch(messages=[helpers.event(space, type_, payload=payload)])


def _extract_calls(agent: FakeAgent) -> int:
    return sum(1 for request in agent.requests if request.task == "ingest.extract")


async def _event_decisions(state: InMemoryStateStore, space: str, message_id: str) -> list[Any]:
    return [
        record
        for record in await state.list(space, prefix="decisions/")
        if record.value.get("trigger") == message_id
    ]


@pytest.mark.anyio
async def test_transient_failure_is_retried_until_exactly_one_decision(tmp_path: Path) -> None:
    agent = helpers.fake_agent(
        {"ingest.extract": _flaky_extract(2, TransientInferenceError("429 rate limited"))}
    )
    runtime, state, _, _ = _build(tmp_path, agent=agent)
    await runtime.start()
    try:
        message = helpers.event("s1", "user.request", payload={"text": "remind me"})
        await runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        with anyio.fail_after(5.0):
            while not await _event_decisions(state, "s1", message.id):
                await anyio.sleep(0.01)
            await anyio.sleep(0.05)
        # the whole handle was retried (nothing committed before the ask), and decided once
        assert len(await _event_decisions(state, "s1", message.id)) == 1
        assert _extract_calls(agent) == 3
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_transient_retry_uses_wall_time_not_the_domain_clock(tmp_path: Path) -> None:
    retry_delays: list[float] = []

    async def frozen_domain_sleep(seconds: float) -> None:
        await asyncio.Event().wait()

    async def fast_retry_sleep(seconds: float) -> None:
        retry_delays.append(seconds)

    agent = helpers.fake_agent(
        {"ingest.extract": _flaky_extract(1, TransientInferenceError("429 rate limited"))}
    )
    runtime, state, _, _ = _build(
        tmp_path,
        agent=agent,
        sleep=frozen_domain_sleep,
        retry_sleep=fast_retry_sleep,
    )
    await runtime.start()
    try:
        message = helpers.event("s1", "user.request", payload={"text": "remind me"})
        await runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        with anyio.fail_after(5.0):
            while not await _event_decisions(state, "s1", message.id):
                await anyio.sleep(0.01)
        assert _extract_calls(agent) == 2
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
    agent = helpers.fake_agent(
        {"ingest.extract": _flaky_extract(1, TransientInferenceError("429 rate limited"))}
    )
    runtime, _, _, _ = _build(tmp_path, agent=agent, retry_sleep=hold, activity=board)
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
async def test_permanent_failure_is_visible_in_the_ledger_and_in_explain(tmp_path: Path) -> None:
    # A permanent failure of a stage is contained by the Core (plan §9.1 rule 9): recorded as a
    # ``ppma.trigger_failed`` event plus an explainable NOOP, and PPMA keeps running.
    tap = DemoTap(CursorPool())
    agent = helpers.fake_agent({"ingest.gate": PermanentInferenceError("malformed JSON")})
    runtime, _, views, _ = _build(tmp_path, agent=agent, observer=tap.observe)
    await runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Plan"})
        await runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        failure = await _wait_for_entry(tap, "s1", "failure")
        assert failure["trigger"] == message.id
        assert "malformed JSON" in str(failure["reason"])
        explanation = await views.explanation("s1", str(failure["decision_id"]))
        assert explanation is not None
        assert explanation.rationale.startswith(f"could not decide on {message.id} because ")
        assert explanation.basis[0].kind == "failure"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_permanent_timer_failure_marks_the_timer_failed(tmp_path: Path) -> None:
    runtime, state, views, _ = _build(tmp_path)
    key = "scheduler/timers/t1"
    await _pending_timer(state, key)
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "plan_step", "timer_key": key, "timer_version": 1}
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
                    "payload": {"kind": "plan_step", "plan_id": "p1"},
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
    runtime, state, _, _ = _build(tmp_path)
    key = "scheduler/timers/t1"
    version = await _pending_timer(state, key)
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "plan_step", "timer_key": key, "timer_version": version}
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
    runtime, state, _, _ = _build(tmp_path)
    key = "scheduler/timers/t1"
    fired = await _pending_timer(state, key)
    await _pending_timer(state, key)  # rescheduled: a newer version of the same key
    trigger = TimerTrigger(
        "s1", "t1", _NOW, {"kind": "plan_step", "timer_key": key, "timer_version": fired}
    )
    await runtime._record_failure(
        LaneItem(trigger=trigger), PermanentInferenceError("bad output"), transient=False
    )
    record = await state.get("s1", key)
    assert record is not None
    assert record.value["status"] == "pending"
