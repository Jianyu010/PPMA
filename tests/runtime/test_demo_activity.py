"""Unit tests for ``ppma.runtime.demo_activity`` — the demo stage's activity board (PPMA#116)."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.epistemic.commit import Applied
from ppma.epistemic.core import Handled
from ppma.epistemic.decisions import ActivationDecision, CommandDraft, DecisionKind
from ppma.epistemic.triggers import EventTrigger, SurfaceChangedTrigger, TimerTrigger
from ppma.gateway import TransientInferenceError
from ppma.persistence.read import CommitProvenance, StateRecord
from ppma.persistence.write import StateChange
from ppma.runtime.demo_activity import DemoActivity
from tests.runtime.helpers import event as make_event

NOW = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)
SPACE = "demo"


class _Wall:
    """A deterministic wall clock: each read steps one second forward from a fixed epoch."""

    def __init__(self, start: datetime = NOW) -> None:
        self._now = start

    def __call__(self) -> datetime:
        self._now += timedelta(seconds=1)
        return self._now


def _event(seq: int) -> EventTrigger:
    return EventTrigger(space=SPACE, seq=seq, message=make_event(SPACE, "notes.ping"))


def _handled(decision_id: str = "d1") -> Handled:
    decision = ActivationDecision(
        decision_id,
        DecisionKind.ISSUE_COMMAND,
        "why",
        commands=(CommandDraft("notes", "ui.notify", {}, 0.5, True, "r"),),
    )
    return Handled(decision=decision, applied=Applied(version=1, commands=(), events=()))


def _board(state: InMemoryStateStore | None = None) -> DemoActivity:
    return DemoActivity(sim_clock=lambda: NOW, wall_clock=_Wall(), state=state)


async def _commit(state: InMemoryStateStore, *changes: StateChange) -> None:
    await state.commit(
        SPACE,
        changes,
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )


async def _command(
    state: InMemoryStateStore,
    command_id: str,
    *,
    expires: datetime | None = None,
    settled: bool = False,
) -> None:
    changes = [
        StateChange(
            key=f"commands/{command_id}",
            value={
                "command_id": command_id,
                "type": "ui.notify",
                "target": "notes",
                "issued_at": NOW.isoformat(),
                "expires_at": expires.isoformat() if expires is not None else None,
            },
        )
    ]
    if settled:
        changes.append(
            StateChange(key=f"calibration/labels/{command_id}", value={"status": "executed"})
        )
    await _commit(state, *changes)


async def _dispatch(state: InMemoryStateStore, dispatch_id: str, status: str) -> None:
    await _commit(
        state,
        StateChange(
            key=f"dispatches/{dispatch_id}",
            value={"title": "T", "status": status, "created_at": NOW.isoformat()},
        ),
    )


@pytest.mark.anyio
async def test_start_allocates_ascending_seq_and_finish_fills_the_decision() -> None:
    board = _board()
    first = board.start(_event(1), "background")
    second = board.start(_event(2), "background")
    assert (first.seq, second.seq) == (1, 2)

    board.finish(first, _handled("d1"))
    assert first.ended_wall is not None
    assert (first.decision_id, first.activation) == ("d1", "issue_command")

    snapshot = await board.snapshot(SPACE)
    assert snapshot["head"] == 2
    assert snapshot["state"] == "working"
    assert snapshot["current"] is not None
    assert snapshot["current"]["seq"] == 2
    assert snapshot["recent"][0]["summary"] == "taking in notes.ping from notes"


@pytest.mark.anyio
async def test_recent_keeps_only_the_last_window_in_order() -> None:
    board = _board()
    for index in range(25):
        activity = board.start(_event(index), "background")
        board.finish(activity, _handled())
    snapshot = await board.snapshot(SPACE)
    assert snapshot["head"] == 25
    assert [item["seq"] for item in snapshot["recent"]] == list(range(6, 26))
    assert snapshot["state"] == "idle"


@pytest.mark.anyio
async def test_state_precedence_working_over_waiting_over_idle() -> None:
    state = InMemoryStateStore()
    board = _board(state)
    assert (await board.snapshot(SPACE))["state"] == "idle"

    await _command(state, "c1", expires=NOW + timedelta(hours=1))
    waiting = await board.snapshot(SPACE)
    assert waiting["state"] == "waiting"
    assert waiting["current"] is None
    assert [wait["id"] for wait in waiting["waiting_for"]] == ["c1"]

    activity = board.start(_event(1), "background")
    working = await board.snapshot(SPACE)
    assert working["state"] == "working"
    assert working["current"] is not None
    assert working["current"]["seq"] == 1

    board.finish(activity, None)
    assert (await board.snapshot(SPACE))["state"] == "waiting"


@pytest.mark.anyio
async def test_a_retrying_trigger_reports_waiting_and_clears() -> None:
    board = _board()
    trigger = _event(1)
    board.retrying(trigger, "background", 2, 6, 8.0, TransientInferenceError("429 at hxxp://x"))

    waiting = await board.snapshot(SPACE)
    assert waiting["state"] == "waiting"
    assert waiting["current"] is None
    retries = [wait for wait in waiting["waiting_for"] if wait["kind"] == "retry"]
    assert len(retries) == 1
    entry = retries[0]
    assert entry["lane"] == "background"
    assert entry["trigger"] == "taking in notes.ping from notes"
    assert entry["summary"] == (
        'retrying "taking in notes.ping from notes" after a model-call failure '
        "(attempt 2/6, next try in 8 s): TransientInferenceError"
    )
    assert "hxxp://x" not in entry["summary"]

    board.retry_done(trigger)
    assert (await board.snapshot(SPACE))["state"] == "idle"
    assert (await board.snapshot(SPACE))["waiting_for"] == []


@pytest.mark.anyio
async def test_working_wins_over_a_retrying_trigger() -> None:
    board = _board()
    trigger = _event(1)
    board.retrying(trigger, "background", 1, 3, 1.0, TransientInferenceError("boom"))
    board.start(_event(2), "interactive")

    working = await board.snapshot(SPACE)
    assert working["state"] == "working"
    assert any(wait["kind"] == "retry" for wait in working["waiting_for"])


@pytest.mark.anyio
async def test_waiting_for_skips_settled_and_expired_commands_and_finished_dispatches() -> None:
    state = InMemoryStateStore()
    board = _board(state)
    await _command(state, "pending", expires=NOW + timedelta(hours=1))
    await _command(state, "settled", expires=NOW + timedelta(hours=1), settled=True)
    await _command(state, "expired", expires=NOW - timedelta(minutes=1))
    await _dispatch(state, "reviewing", "reviewing")
    await _dispatch(state, "run", "running")
    await _dispatch(state, "done", "completed")

    waits = (await board.snapshot(SPACE))["waiting_for"]
    assert [(wait["kind"], wait["id"]) for wait in waits] == [
        ("command", "pending"),
        ("dispatch", "reviewing"),
        ("dispatch", "run"),
    ]


@pytest.mark.anyio
async def test_summaries_names_a_hub_for_an_action_and_a_kind_for_a_timer() -> None:
    state = InMemoryStateStore()
    board = _board(state)
    await _commit(
        state,
        StateChange(key="surface/hubs/h1", value={"hub_id": "h1", "summary": "Weekly tennis"}),
    )
    action = board.start(SurfaceChangedTrigger(SPACE, ("surface/hubs/h1",), NOW, 1), "background")
    timer = board.start(TimerTrigger(SPACE, "t1", NOW, {"kind": "hub_action"}), "background")
    assert (timer.phase, timer.summary) == ("timer", "timer: hub_action")
    # The hub's name is read when a snapshot is taken, never on the lane's path.
    snapshot = await board.snapshot(SPACE)
    assert action.phase == "action"
    assert snapshot["recent"][0]["summary"] == "reviewing Weekly tennis"


@pytest.mark.anyio
async def test_a_fresh_board_starts_idle_at_head_zero() -> None:
    old = _board()
    activity = old.start(_event(1), "background")
    old.finish(activity, _handled())

    fresh = _board()
    assert await fresh.snapshot(SPACE) == {
        "state": "idle",
        "current": None,
        "waiting_for": [],
        "failed_dispatches": [],
        "head": 0,
        "recent": [],
    }


class _SlowHubs(InMemoryStateStore):
    """A state store whose hub lookups block until released (a slow read during ``start``)."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def get(self, space: str, key: str) -> StateRecord | None:
        if key.startswith("surface/hubs/"):
            await self.release.wait()
        return await super().get(space, key)


@pytest.mark.anyio
async def test_start_never_waits_on_the_store() -> None:
    # Codex review on #131: the board is diagnostic; a slow hub lookup must not delay the lane's
    # hand-off to the Core. start() reads nothing, so it returns at once with seqs in order.
    state = _SlowHubs()
    board = _board(state)
    surface = board.start(SurfaceChangedTrigger(SPACE, ("surface/hubs/h1",), NOW, 1), "background")
    event = board.start(_event(1), "interactive")
    assert (surface.seq, event.seq) == (1, 2)
    assert surface.summary == "reviewing the surface"


class _BrokenHubs(InMemoryStateStore):
    """A state store whose hub lookups fail."""

    async def get(self, space: str, key: str) -> StateRecord | None:
        if key.startswith("surface/hubs/"):
            raise RuntimeError("store down")
        return await super().get(space, key)


@pytest.mark.anyio
async def test_a_failing_hub_lookup_never_breaks_start_or_status() -> None:
    board = _board(_BrokenHubs())
    activity = board.start(SurfaceChangedTrigger(SPACE, ("surface/hubs/h1",), NOW, 1), "x")
    snapshot = await board.snapshot(SPACE)
    assert snapshot["current"]["seq"] == activity.seq
    assert snapshot["current"]["summary"] == "reviewing the surface"


@pytest.mark.anyio
async def test_a_running_activity_outlives_the_history_window() -> None:
    # Codex review on #131: newer finished activities must not evict one that is still running.
    board = DemoActivity(sim_clock=lambda: NOW, wall_clock=_Wall(), state=None, window=2)
    running = board.start(_event(1), "interactive")
    for seq in (2, 3, 4):
        board.finish(board.start(_event(seq), "interactive"), _handled(f"d{seq}"))

    snapshot = await board.snapshot(SPACE)

    assert snapshot["state"] == "working"
    assert snapshot["current"]["seq"] == running.seq
    # `recent` stays the newest `window` (Codex review): the aged-out runner is `current` only.
    assert [entry["seq"] for entry in snapshot["recent"]] == [3, 4]

    board.finish(running, _handled("d1"))
    # Once it ends, `recent` is again the newest `window` activities by seq (Codex review: the
    # protected one must not have pushed a newer one out for good).
    assert [entry["seq"] for entry in (await board.snapshot(SPACE))["recent"]] == [3, 4]


class _SlowList(InMemoryStateStore):
    """A state store whose ``list`` blocks until released (a slow read during ``snapshot``)."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        await self.release.wait()
        return await super().list(space, prefix=prefix)


@pytest.mark.anyio
async def test_a_snapshot_describes_one_instant() -> None:
    # Codex review on #131: an activity finishing while the waits are read must not leave
    # `current` from before the read and `recent` from after it.
    state = _SlowList()
    board = _board(state)
    state.release.set()
    activity = board.start(_event(1), "interactive")
    state.release.clear()

    pending = asyncio.create_task(board.snapshot(SPACE))
    await asyncio.sleep(0)
    board.finish(activity, _handled())
    state.release.set()
    snapshot = await pending

    ended = [entry for entry in snapshot["recent"] if entry["ended_wall"] is not None]
    assert snapshot["current"] is None
    assert snapshot["state"] == "idle"
    assert [entry["seq"] for entry in ended] == [activity.seq]


class _SettlesMidRead(InMemoryStateStore):
    """Commits the command's outcome right after the first labels read (an outcome mid-read)."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        records = await super().list(space, prefix=prefix)
        if self.armed and prefix.startswith("calibration/labels/"):
            self.armed = False
            await _commit(
                self, StateChange(key="calibration/labels/c1", value={"status": "executed"})
            )
        return records


@pytest.mark.anyio
async def test_waiting_for_never_reports_a_command_settled_during_the_read() -> None:
    # Codex review on #131: the labels and commands reads must describe one state version.
    state = _SettlesMidRead()
    await _command(state, "c1")
    board = _board(state)
    state.armed = True

    snapshot = await board.snapshot(SPACE)

    assert snapshot["waiting_for"] == []
    assert snapshot["state"] == "idle"


def test_a_failing_board_call_never_reaches_the_lane() -> None:
    # The Runtime runs every board call through `_observe`: a broken diagnostic is logged and
    # the trigger still goes to the Core.
    from ppma.runtime.service import _observe

    def broken() -> int:
        raise RuntimeError("board down")

    assert _observe(broken) is None
    assert _observe(lambda: 7) == 7
