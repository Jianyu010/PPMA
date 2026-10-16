"""Restart recovery and the v0 seams in ``ppma.runtime.service`` (plan §9.2).

``start()`` re-queues a marked space's pending wake records; a command whose decision committed
its expiry as a durable timer is not scheduled in memory as well; ``inbound_max_hold`` reaches
the demo sequencer. No model call, no wall-clock wait: the lane's ``submit_detached`` is replaced
by a recorder so nothing queued is ever handled.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core import records
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer, command_id
from ppma.core.core import EpistemicCore, Handled
from ppma.core.decisions import ActivationDecision, BasisRef, CommandDraft, DecisionKind, Delta
from ppma.core.deliberation import Deliberation
from ppma.core.gate import Gate
from ppma.core.triggers import BACKGROUND, SurfaceChangedTrigger
from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.missions.sandbox import Sandbox
from ppma.runtime.ingress.router import Router
from ppma.runtime.lanes import LaneItem
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

NOW = datetime(2026, 10, 16, 8, tzinfo=UTC)
DECISION_ID = "01K7Q0GRYV4F8E6PXZB6H0X9M0"


def _build(
    state: InMemoryStateStore,
    *,
    inbound_quiet: float | None = None,
    inbound_max_hold: float = 60.0,
) -> tuple[Runtime, Committer]:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    gate = Gate(state)
    core = EpistemicCore(
        Deliberation(FakeGenerator(), state, gate), gate, FixedCalibrator(), committer
    )
    runtime = Runtime(
        core,
        Router(FakeDecider()),
        ledger,
        FakeHarness(),
        Sandbox(Path("/nonexistent-sandbox")),
        clock=lambda: NOW,
        state=state,
        recovery_spaces=(),
        inbound_quiet=inbound_quiet,
        inbound_max_hold=inbound_max_hold,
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


# ---------------------------------------------------------------- durable expiries


def _draft() -> CommandDraft:
    return CommandDraft(
        target="calendar",
        type="calendar.add_block",
        args={},
        confidence=0.9,
        calibrated=False,
        rationale="r",
        expires_at=NOW + timedelta(hours=1),
    )


@pytest.mark.anyio
async def test_schedule_command_expiries_skips_a_command_with_a_committed_expiry_timer() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, committer = _build(state)
    durable, in_memory = command_id(DECISION_ID, 0), command_id(DECISION_ID, 1)
    decision = ActivationDecision(
        decision_id=DECISION_ID,
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="why",
        basis=(BasisRef(kind="event", ref="m1"),),
        deltas=(
            Delta(
                key=f"scheduler/timers/expiry:{durable}",
                value={"status": "pending", "due_at": (NOW + timedelta(hours=1)).isoformat()},
            ),
        ),
        commands=(_draft(), _draft()),
    )
    applied = await committer.apply("s1", decision, trigger="m1", confidences=(0.5, 0.5))
    assert [entry.message.id for entry in applied.commands] == [durable, in_memory]
    try:
        runtime._schedule_command_expiries("s1", Handled(decision=decision, applied=applied))
        assert {task.get_name() for task in runtime._tasks} == {f"expiry:{in_memory}"}
    finally:
        await runtime.stop()
    assert runtime._tasks == set()


# ---------------------------------------------------------------- sequencer knobs


def test_inbound_max_hold_reaches_the_sequencer() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    runtime, _ = _build(state, inbound_quiet=0.01, inbound_max_hold=600.0)
    assert runtime._sequencer is not None
    assert runtime._sequencer._max_hold == 600.0
    without, _ = _build(state)
    assert without._sequencer is None
