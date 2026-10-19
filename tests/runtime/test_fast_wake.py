"""#405: the Runtime's half of the early wake — what it queues, and in which order.

The Runtime's guarantee is one of *submission* order, not of execution: a lane has more than one
worker, so two items it was handed may run concurrently. The ordering tests pin that with the
lane's ``submit_detached`` replaced by a recorder, so no model is asked at all; the last test runs
the whole doorbell → Core → ledger path on the fake agent, draining what the lane was handed in
that same submission order so the interleaving is the test's and not the scheduler's.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.commit import Applied, Committer
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.ingestor import progress as ingest_progress
from ppma.core.triggers import (
    BACKGROUND,
    RESPONSES,
    SURFACE_TRIGGER_PREFIXES,
    ContinuationTrigger,
    EventTrigger,
    SurfaceChangedTrigger,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.missions.sandbox import Sandbox
from ppma.runtime.lanes import LaneItem
from ppma.runtime.service import Runtime
from ppma_contracts.envelope import Kind, Message
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.standard import UI_NOTIFY
from tests.api import system_helpers as v0
from tests.runtime import helpers

pytestmark = pytest.mark.anyio

_SPACE = "space1"

GATE: dict[str, Any] = {
    "verdict": "digest",
    "categories": ["fact"],
    "reason": "the user just logged a meal and is waiting",
    "fast": True,
}
"""A gate answer that asks for the early wake (the Ingestor's ``fast`` flag, #405 §1)."""


def _notify() -> dict[str, Any]:
    """The one ``ui.notify`` the Commander answers both wakes with."""
    return v0.notify([], target="notes", title="Meal logged", body="Logged.")


def _recorder(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> list[LaneItem]:
    """Every item the background lane is handed, instead of running it."""
    queued: list[LaneItem] = []
    monkeypatch.setattr(runtime._lanes[BACKGROUND.name], "submit_detached", queued.append)
    monkeypatch.setattr(runtime._lanes[RESPONSES.name], "submit_detached", queued.append)
    return queued


def _restart(built: helpers.Built, root: Path) -> helpers.Built:
    """A second Runtime over the same stores and the same agent, as a restart builds one."""
    committer = Committer(built.ledger, built.state, clock=helpers.utcnow)
    wired = wire_core(
        committer,
        built.state,
        built.ledger,
        built.agent,
        calibrator=FixedCalibrator(),
        clock=helpers.utcnow,
        ids=new_ulid,
        fast_events=True,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        built.ledger,
        wired.harness,
        Sandbox(root),
        clock=helpers.utcnow,
        state=built.state,
    )
    return helpers.Built(
        runtime=runtime,
        core=wired.core,
        ledger=built.ledger,
        state=built.state,
        views=wired.views,
        agent=built.agent,
        router=wired.router,
    )


async def _stop_at_the_gate(built: helpers.Built) -> tuple[Message, Handled]:
    """Handle one app event the way the early path does: gate, commit, and stop there."""
    message = helpers.event(_SPACE, "notes.logged", payload={"text": "Lunch"})
    ingested = await built.core.ingest(message)
    handled = await built.core.handle(
        EventTrigger(space=_SPACE, seq=ingested.entry.seq, message=message), BACKGROUND
    )
    return message, handled


def _tasks(built: helpers.Built) -> list[str]:
    return [request.task for request in built.agent.requests]


# ---------------------------------------------------------------- what is queued, and when


async def test_the_early_wake_and_continuation_share_the_reserved_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One handle queues both fast-path items on the single-worker response lane, in order."""
    built = helpers.build_runtime(
        tmp_path, agent=FakeAgent({"ingest.gate": GATE}), fast_events=True
    )
    queued: list[LaneItem] = []
    monkeypatch.setattr(built.runtime._lanes[BACKGROUND.name], "submit_detached", queued.append)
    monkeypatch.setattr(built.runtime._lanes[RESPONSES.name], "submit_detached", queued.append)
    message = helpers.event(_SPACE, "notes.logged", payload={"text": "Lunch"})
    ingested = await built.core.ingest(message)

    handled = await built.runtime._handle(
        EventTrigger(space=_SPACE, seq=ingested.entry.seq, message=message), BACKGROUND, None
    )

    assert built.runtime._lanes[RESPONSES.name]._profile == RESPONSES
    assert built.runtime._lanes[RESPONSES.name]._concurrency == 1
    assert built.runtime._lanes[BACKGROUND.name].busy is False
    assert len(queued) == 2
    assert [type(item.trigger).__name__ for item in queued] == [
        "SurfaceChangedTrigger",
        "ContinuationTrigger",
    ], "the wake runs first; the extraction it could not do follows it"
    assert _tasks(built) == ["ingest.gate"], "the lanes were handed both items with nothing read"
    surface = queued[0].trigger
    assert isinstance(surface, SurfaceChangedTrigger)
    assert surface.space == _SPACE
    assert surface.diff == tuple(
        delta.key
        for delta in handled.decision.deltas
        if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
    ), "the early wake's own record is what wakes the Commander"
    assert surface.version == handled.applied.version
    assert surface.causes == (message.id,)
    assert queued[1].trigger == ContinuationTrigger(space=_SPACE, event_id=message.id)


async def test_the_setting_off_queues_only_the_surface_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, the same verdict is a digest verdict: the whole ingestion runs inside the handle."""
    built = helpers.build_runtime(tmp_path, agent=FakeAgent({"ingest.gate": GATE}))
    queued = _recorder(built.runtime, monkeypatch)
    message = helpers.event(_SPACE, "notes.logged", payload={"text": "Lunch"})
    ingested = await built.core.ingest(message)

    handled = await built.runtime._handle(
        EventTrigger(space=_SPACE, seq=ingested.entry.seq, message=message), BACKGROUND, None
    )

    assert [type(item.trigger).__name__ for item in queued] == ["SurfaceChangedTrigger"]
    assert handled.owed == (), "nothing was left owed, so nothing owes a continuation"
    assert _tasks(built) == [
        "ingest.gate",
        "ingest.extract",
        "ingest.jurisdiction",
    ], "the default path reads the event before the Commander is woken"


async def test_a_restart_queues_the_owed_wake_before_the_owed_continuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``start()`` re-queues in the order the live path queued in, and asks no model (#405 §2)."""
    built = helpers.build_runtime(
        tmp_path, agent=FakeAgent({"ingest.gate": GATE}), fast_events=True
    )
    message, handled = await _stop_at_the_gate(built)
    assert handled.owed == (ContinuationTrigger(space=_SPACE, event_id=message.id),)

    restarted = _restart(built, tmp_path)
    queued: dict[str, list[LaneItem]] = {BACKGROUND.name: [], RESPONSES.name: []}
    for lane_name in queued:
        monkeypatch.setattr(
            restarted.runtime._lanes[lane_name],
            "submit_detached",
            queued[lane_name].append,
        )
    await restarted.runtime.start()
    try:
        assert [type(item.trigger).__name__ for item in queued[RESPONSES.name]] == [
            "SurfaceChangedTrigger",
            "ContinuationTrigger",
        ], "the due fast wake and continuation share the reserved lane after restart"
        assert queued[RESPONSES.name][1].trigger == ContinuationTrigger(
            space=_SPACE, event_id=message.id
        )
        assert queued[BACKGROUND.name] == []
        assert _tasks(built) == ["ingest.gate"], "the restart asked the model nothing"
    finally:
        await restarted.runtime.stop()


async def test_a_continuation_without_surface_deltas_is_still_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delta-less handled result still queues its continuation without a wake record."""
    built = helpers.build_runtime(tmp_path, fast_events=True)
    message = helpers.event(_SPACE, "notes.logged", payload={"text": "Lunch"})
    continuation = ContinuationTrigger(space=_SPACE, event_id=message.id)
    handled = Handled(
        decision=ActivationDecision(
            decision_id="d1", kind=DecisionKind.NOOP, rationale="recovered", basis=()
        ),
        applied=Applied(version=1, commands=(), events=()),
        owed=(continuation,),
    )

    async def handle(*_args: Any, **_kwargs: Any) -> Handled:
        return handled

    monkeypatch.setattr(built.runtime._core, "handle", handle)
    queued: list[LaneItem] = []
    monkeypatch.setattr(built.runtime._lanes[BACKGROUND.name], "submit_detached", queued.append)

    await built.runtime._handle(
        EventTrigger(space=_SPACE, seq=1, message=message), BACKGROUND, None
    )

    assert [item.trigger for item in queued] == [continuation]


# ---------------------------------------------------------------- the whole path


async def _ran_out(built: helpers.Built, message: Message) -> bool:
    """Whether the event's chain is done: no wake record is due and the ingestion committed.

    ``settle`` is not usable here: the notify it issues carries a committed expiry timer, which a
    lane counts as outstanding work. Both wakes consume their own record, so "nothing is due" is
    the end of the chain.
    """
    if await built.state.list(_SPACE, prefix=WAKE_PREFIX):
        return False
    stored = await built.state.get(_SPACE, ingest_progress.progress_key(message.id))
    progress = ingest_progress.parse(stored.value) if stored is not None else None
    return progress is not None and not progress.owed()


async def _drain(built: helpers.Built, queued: list[LaneItem], *, rounds: int = 20) -> None:
    """Run what the lane was handed, in submission order, until nothing is left (#405).

    The lane's workers are replaced by this loop so that the interleaving belongs to the test and
    not to the scheduler: ``background`` runs two items at once, and whether the early wake or the
    extraction commits first would otherwise decide whether the duplicate notice was withheld. The
    path the test still exercises is the real one — the doorbell, ``Runtime._handle`` (wake and
    continuation scheduling, timer refresh) and the Core's own commits on a real ledger and state.
    The lane's worker, retry and liveness machinery is not what #405 changed (tests/runtime
    covers it).
    """
    for _ in range(rounds):
        if not queued:
            return
        item = queued.pop(0)
        await built.runtime._handle(item.trigger, BACKGROUND, None)


async def test_the_early_wake_reaches_the_user_and_the_ingestion_still_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent({"ingest.gate": GATE, "command.decide": v0.decide([_notify()])}),
        fast_events=True,
    )
    queued = _recorder(built.runtime, monkeypatch)
    message = helpers.event(_SPACE, "notes.logged", payload={"text": "Lunch"})
    await built.core.register_manifest(v0.manifest())
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[message]))
        await _drain(built, queued)

        assert await _ran_out(built, message), "the chain ended: nothing due, ingestion committed"
        notices = [
            entry.message
            for entry in await built.ledger.read(_SPACE)
            if entry.message.kind is Kind.COMMAND and entry.message.type == UI_NOTIFY
        ]
        assert len(notices) == 1, "the same effect, told once, however many wakes saw the event"
        assert notices[0].target == "notes"
        assert notices[0].confidence == 0.25, "calibrated, never the raw number (invariant 10)"

        # The wake after the ingestion dropped the repeat on the early wake's receipt — not for
        # some other reason: the receipt names the event it already answered.
        rationales = [
            str(record.value.get("rationale", ""))
            for record in await built.state.list(_SPACE, prefix="decisions/")
        ]
        assert [line for line in rationales if "already issued for this event" in line], (
            "the second wake says why it issued nothing"
        )

        stored = await built.state.get(_SPACE, ingest_progress.progress_key(message.id))
        assert stored is not None
        progress = ingest_progress.parse(stored.value)
        assert progress is not None
        assert progress.gate is not None
        assert progress.gate.verdict == "digest"
        assert progress.early is not None
        assert progress.early.status == "taken"
        assert progress.ingestion is not None
        assert progress.ingestion.status == ingest_progress.COMMITTED

        # The ingestion really finished: what it read is on the surface for the next wake.
        assert len(await built.state.list(_SPACE, prefix="surface/entries/")) == 1
    finally:
        await built.runtime.stop()
