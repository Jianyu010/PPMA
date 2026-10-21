"""Restart recovery and the v0 seams in ``ppma.runtime.service`` (plan §9.2).

``start()`` re-queues a marked space's pending wake records. No model call, no wall-clock wait: the
lane's ``submit_detached`` is replaced by a recorder so nothing queued is ever handled.

A Worker still ``running`` a dispatch whose record is final (its review commit was cut off after
the report's) is settled once on start, from that record (ADR-0041 point 10, #917).
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core import records
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import ResumedDispatch
from ppma.core.decisions import DispatchRequest
from ppma.core.history import ENTRIES
from ppma.core.triggers import BACKGROUND, SurfaceChangedTrigger
from ppma.core.workers import (
    MessageKind,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
    entry_key,
    parse_worker,
    worker_record_key,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.harness import Budget
from ppma.missions.sandbox import Sandbox
from ppma.runtime.lanes import LaneItem
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid

NOW = datetime(2026, 10, 16, 8, tzinfo=UTC)
DECISION_ID = "01K7Q0GRYV4F8E6PXZB6H0X9M0"
WORKER_KEY = entry_key("g1")
RUNNING_DISPATCH = "d-running"


def _build(state: InMemoryStateStore, *, workers: bool = False) -> tuple[Runtime, Committer]:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW, workers=workers)
    wired = wire_core(
        committer,
        state,
        ledger,
        FakeAgent(clock=lambda: NOW),
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=new_ulid,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(Path("/nonexistent-sandbox")),
        clock=lambda: NOW,
        state=state,
    )
    return runtime, committer


async def _write(state: InMemoryStateStore, space: str, key: str, value: dict[str, str]) -> None:
    await state.commit(
        space,
        (StateChange(key=key, value=value),),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )


def _recorder(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> list[LaneItem]:
    queued: list[LaneItem] = []
    monkeypatch.setattr(runtime._lanes[BACKGROUND.name], "submit_detached", queued.append)
    return queued


# ---------------------------------------------------------------- start(): wake records


@pytest.mark.anyio
async def test_start_queues_a_surface_trigger_for_a_marked_spaces_wake_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state)
    await committer.mark_space("s1")
    await _write(state, "s1", "surface/wake/w1", {"kind": "answer"})
    await _write(state, "s1", "surface/wake/w2", {"kind": "until"})
    await _write(state, "s1", "surface/entries/e1", {"text": "not a wake"})
    # An unmarked space's wake records are not recovered: the marker is what start() lists.
    await _write(state, "s9", "surface/wake/w9", {"kind": "answer"})
    queued = _recorder(runtime, monkeypatch)
    await runtime.start()
    try:
        assert len(queued) == 1
        trigger = queued[0].trigger
        assert isinstance(trigger, SurfaceChangedTrigger)
        assert trigger.space == "s1"
        assert trigger.diff == ("surface/wake/w1", "surface/wake/w2")
        assert trigger.causes == ()
        assert trigger.version == await state.version("s1")
        assert trigger.at == NOW
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_start_queues_nothing_for_a_marked_space_without_wake_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state)
    await committer.mark_space("s1")
    await _write(state, "s1", "surface/entries/e1", {"text": "an entry, no wake"})
    await _write(state, "s1", "surface/work/c1", {"status": "open"})
    queued = _recorder(runtime, monkeypatch)
    await runtime.start()
    try:
        assert queued == []
        marked = await state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX)
        assert [record.key for record in marked] == [records.space_key("s1")]
    finally:
        await runtime.stop()


# ---------------------------------------------------------------- worker settlement (#917)

SPACE = "s1"
GOAL_ENTRY = {
    "entry_id": "g1",
    "category": "goal",
    "claim": {"text": "Ship the worker lifecycle"},
    "origin": "inferred",
    "confidence": 0.9,
    "tier": "situation",
    "times": {
        "first_seen": NOW.isoformat(),
        "last_seen": NOW.isoformat(),
        "last_changed": NOW.isoformat(),
    },
}


def _request(goal: str = "Plan the next step") -> DispatchRequest:
    return DispatchRequest(
        title="Plan",
        goal=goal,
        completion_criteria=("a plan exists",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sources=("g1",),
        sensitivity=frozenset({Sensitivity.GENERAL.value}),
        work=WORKER_KEY,
    )


async def _seed_worker(
    state: InMemoryStateStore, *, pending: tuple[PendingInput, ...] = ()
) -> None:
    """A live Worker still ``running`` a dispatch whose report commit landed."""
    worker = WorkerRecord(
        key=WORKER_KEY,
        partition=Partition(space=SPACE, labels=(Sensitivity.GENERAL,), engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        base_tokens=500,
        watermark=0,
        status=WorkerStatus.PENDING if pending else WorkerStatus.RUNNING,  # as route leaves it
        running=RUNNING_DISPATCH,
        dispatches=(RUNNING_DISPATCH,),
        current=TranscriptMessage(kind=MessageKind.INPUT, text="Mission: Plan the next step"),
        pending=pending,
        created_at=NOW - timedelta(hours=1),
        last_input_at=NOW - timedelta(hours=1),
    )
    await state.commit(
        SPACE,
        (StateChange(worker_record_key(WORKER_KEY), worker.model_dump(mode="json")),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _seed_dispatch(
    state: InMemoryStateStore, status: DispatchStatus, summary: str = "done"
) -> None:
    """The dispatch record as the mission report's commit left it: final, envelope kept."""
    request = _request()
    record = records.dispatch_delta(
        RUNNING_DISPATCH,
        title="Plan",
        status=status,
        decision_id=DECISION_ID,
        requested_by="ppma",
        created_at=NOW.isoformat(),
    )
    assert record.value is not None
    await state.commit(
        SPACE,
        (
            StateChange(
                records.dispatch_key(RUNNING_DISPATCH),
                {
                    **record.value,
                    **records.dispatch_request_fields(request),
                    "attempt": 1,
                    "summary": summary,
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _seed_goal(state: InMemoryStateStore) -> None:
    await state.commit(
        SPACE,
        (StateChange(f"{ENTRIES}g1", GOAL_ENTRY),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _worker(state: InMemoryStateStore) -> WorkerRecord:
    record = await state.get(SPACE, worker_record_key(WORKER_KEY))
    assert record is not None
    return parse_worker(record.value)


@pytest.mark.anyio
async def test_a_worker_whose_review_was_cut_off_after_its_report_is_settled_on_start() -> None:
    """The dispatch record is final but the Worker still runs it: settled once, from the record."""
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state, workers=True)
    await committer.mark_space(SPACE)
    await _seed_goal(state)
    await _seed_worker(state)
    await _seed_dispatch(state, DispatchStatus.COMPLETED)
    await runtime._core.start()
    try:
        worker = await _worker(state)
        assert worker.status is WorkerStatus.IDLE
        assert worker.running is None
        assert [message.kind for message in worker.transcript] == [
            MessageKind.BASE,
            MessageKind.INPUT,
            MessageKind.REPORT,
            MessageKind.VERDICT,
        ]
        assert worker.transcript[2].text == "done", "the record's summary is the report"
        assert "accepted" in worker.transcript[3].text
        assert runtime._core.resumed_dispatches() == [], "nothing is left to run"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_failed_missions_cut_off_review_settles_with_a_rejected_verdict() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state, workers=True)
    await committer.mark_space(SPACE)
    await _seed_goal(state)
    await _seed_worker(state)
    await _seed_dispatch(state, DispatchStatus.FAILED, summary="it broke")
    await runtime._core.start()
    try:
        worker = await _worker(state)
        assert worker.status is WorkerStatus.IDLE
        assert worker.transcript[2].text == "it broke"
        assert "rejected" in worker.transcript[3].text
        assert worker.rejected_in_row == 1
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_settled_workers_pending_inputs_start_one_next_mission_on_start() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state, workers=True)
    await committer.mark_space(SPACE)
    await _seed_goal(state)
    waiting = PendingInput(
        events=("ev-2",),
        decision_id="dec-2",
        request=records.dispatch_request_fields(_request("Also the next step")),
        at=NOW - timedelta(minutes=30),
    )
    await _seed_worker(state, pending=(waiting,))
    await _seed_dispatch(state, DispatchStatus.COMPLETED)
    await runtime._core.start()
    try:
        worker = await _worker(state)
        assert worker.status is WorkerStatus.RUNNING, "the next mission took the Worker"
        assert worker.running is not None
        assert worker.running != RUNNING_DISPATCH, "a fresh next mission, not the old one"
        (resumed,) = runtime._core.resumed_dispatches()
        assert isinstance(resumed, ResumedDispatch)
        assert resumed.space == SPACE
        assert resumed.dispatch_id == worker.running
        assert resumed.attempt == 1
        assert resumed.request.work == WORKER_KEY
        record = await state.get(SPACE, records.dispatch_key(resumed.dispatch_id))
        assert record is not None
        assert record.value["status"] == DispatchStatus.QUEUED.value
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_resumed_in_flight_dispatch_keeps_its_worker_running() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state, workers=True)
    await committer.mark_space(SPACE)
    await _seed_goal(state)
    await _seed_worker(state)
    await _seed_dispatch(state, DispatchStatus.RUNNING)
    await runtime._core.start()
    try:
        worker = await _worker(state)
        assert worker.status is WorkerStatus.RUNNING
        assert worker.running == RUNNING_DISPATCH, "nothing else changes for an in-flight mission"
        (resumed,) = runtime._core.resumed_dispatches()
        assert resumed.dispatch_id == RUNNING_DISPATCH, "the run itself is re-queued (#171)"
        assert resumed.attempt == 2
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_restart_archives_an_overdue_idle_worker_exactly_once(tmp_path: Path) -> None:
    """Timer reconciliation after a restart archives an overdue Worker once (ADR-0041 point 8)."""
    import anyio

    from ppma.core.workers.lifecycle import idle_timer_delta
    from ppma.core.workers.stats import ARCHIVED, STATS_KEY

    state = InMemoryStateStore(clock=lambda: NOW)
    idle = WorkerRecord(
        key=WORKER_KEY,
        partition=Partition(space=SPACE, labels=(Sensitivity.GENERAL,), engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=0,
        created_at=NOW - timedelta(days=30),
        last_input_at=NOW - timedelta(days=30),
    )
    armed = idle_timer_delta(WORKER_KEY, idle.last_input_at + timedelta(days=7))
    await state.commit(
        SPACE,
        (
            StateChange(worker_record_key(WORKER_KEY), idle.model_dump(mode="json")),
            StateChange(armed.key, armed.value),
        ),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    for generation in range(2):
        runtime, committer = _build(state, workers=True)
        await committer.mark_space(SPACE)
        await runtime.start()
        try:
            with anyio.fail_after(10.0):
                while await state.get(SPACE, worker_record_key(WORKER_KEY)) is not None:
                    await anyio.sleep(0.01)
            await anyio.sleep(0.2)  # let a second, wrong fire land if there were one
        finally:
            await runtime.stop()
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert sum(stats.value[ARCHIVED].values()) == 1, f"generation {generation}"
