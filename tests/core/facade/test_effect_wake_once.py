"""One contradiction is one wake, whichever review reads it (#1849 F2).

The app can answer an effect while the mission that proposed it still runs — a plan step's
command, say. The mission's report-time review then reads the same answer itself, so the event
that carries it leaves both the transcript and the wake to that review: continuing a transcript
that does not exist yet, and waking the Commander for the answer a second time, would be one
contradiction told twice.
"""

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from ppma.core import effects
from ppma.core.commander.wakes import EFFECT_CONTRADICTED, wake_key
from ppma.core.facade.commits import Commit
from ppma.core.facade.events import Events
from ppma.core.facade.workers import contradiction_refs
from ppma.core.records import dispatch_key
from ppma.core.workers.keys import worker_record_key
from ppma.core.workers.model import (
    MessageKind,
    Partition,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.core.workers.review import EffectReport
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

SPACE = "personal"
NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
WORK = "code://github/acme/notes/issues/1"
SETTLED_WORK = "code://github/acme/notes/issues/2"
DISPATCH = "d-running"
SETTLED = "d-settled"
COMMAND = "cmd-1"
ITEM = "blk-1"


def _removal() -> Message:
    """The app's report of the item it made gone."""
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="notes.block_removed",
        space=SPACE,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"id": ITEM},
    )


def _effect_record(proposed_by: tuple[str, ...]) -> effects.Effect:
    return effects.Effect(
        command_id=COMMAND,
        target="notes",
        type="notes.add_block",
        proposed_by=proposed_by,
        issued_at=NOW,
        window_ends_at=NOW + effects.EFFECT_WINDOW,
        item_ids=(ITEM,),
    )


def _effect(proposed_by: tuple[str, ...]) -> StateChange:
    return StateChange(
        key=effects.effect_key(COMMAND), value=_effect_record(proposed_by).model_dump(mode="json")
    )


def _dispatch(dispatch_id: str, work: str) -> StateChange:
    return StateChange(
        key=dispatch_key(dispatch_id),
        value={"goal": "check the plan", "budget": {"max_wall_seconds": 300}, "work": work},
    )


def _worker(key: str, *, running: str | None) -> StateChange:
    worker = WorkerRecord(
        key=key,
        partition=Partition(space=SPACE, engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=0,
        status=WorkerStatus.RUNNING if running is not None else WorkerStatus.IDLE,
        running=running,
        created_at=NOW,
        last_input_at=NOW,
    )
    return StateChange(key=worker_record_key(key), value=worker.model_dump(mode="json"))


async def _store(*, running: str | None) -> InMemoryStateStore:
    """An effect of ``DISPATCH``, and its Worker running that dispatch or done with it."""
    store = InMemoryStateStore(clock=lambda: NOW)
    await store.commit(
        SPACE,
        (_effect((DISPATCH,)), _dispatch(DISPATCH, WORK), _worker(WORK, running=running)),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    return store


async def _mixed_store() -> InMemoryStateStore:
    """One effect two missions proposed: one settled, one still running its dispatch."""
    store = InMemoryStateStore(clock=lambda: NOW)
    await store.commit(
        SPACE,
        (
            _effect((SETTLED, DISPATCH)),
            _dispatch(SETTLED, SETTLED_WORK),
            _dispatch(DISPATCH, WORK),
            _worker(SETTLED_WORK, running=None),
            _worker(WORK, running=DISPATCH),
        ),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    return store


def _events(store: InMemoryStateStore) -> Events:
    """The event handlers with just the state and ids this path reads."""
    events = Events.__new__(Events)
    ids = iter(range(1000))
    events._commit = cast(Commit, _Commit(store))
    events._ids = lambda: f"id-{next(ids)}"
    return events


class _Commit:
    """The commit seam as far as ``_effect_verdicts`` reads it: the state and the clock."""

    def __init__(self, state: InMemoryStateStore) -> None:
        self.state = state

    @staticmethod
    def clock() -> datetime:
        return NOW


def _wakes(deltas: tuple[Any, ...]) -> list[Any]:
    return [delta for delta in deltas if (delta.value or {}).get("kinds") == [EFFECT_CONTRADICTED]]


@pytest.mark.anyio
async def test_a_running_missions_contradiction_leaves_the_wake_to_its_review() -> None:
    events = _events(await _store(running=DISPATCH))

    deltas = await events._effect_verdicts(SPACE, (_removal(),))

    # The record is written — the evidence is real — and neither a transcript nor a wake follows:
    # the review still to run reads the same answer and wakes the Commander for it.
    assert [delta.key for delta in deltas] == [effects.effect_key(COMMAND)]
    assert (deltas[0].value or {}).get("verdict") == effects.CONTRADICTED
    assert _wakes(deltas) == []


@pytest.mark.anyio
async def test_the_same_contradiction_continued_by_a_settled_workers_review_wakes_once() -> None:
    events = _events(await _store(running=None))

    deltas = await events._effect_verdicts(SPACE, (_removal(),))

    # Nothing is left to a later review here: the transcript says what the app reported, and the
    # Commander is woken for it once.
    worker_delta = [delta for delta in deltas if delta.key == worker_record_key(WORK)]
    assert len(worker_delta) == 1
    texts = [message["text"] for message in (worker_delta[0].value or {})["transcript"]]
    assert any("continued" in text and ITEM in text for text in texts)
    assert [wake.key for wake in _wakes(deltas)] == [wake_key("id-0")]


@pytest.mark.anyio
async def test_a_settled_proposer_does_not_wake_for_the_running_ones_contradiction() -> None:
    events = _events(await _mixed_store())

    deltas = await events._effect_verdicts(SPACE, (_removal(),))

    # The settled mission's transcript says what the app reported, and no wake is written for it:
    # the mission still running the other dispatch wakes the Commander once, at its review, which
    # reads the same contradiction (#1849 F8).
    assert _wakes(deltas) == []
    settled = [delta for delta in deltas if delta.key == worker_record_key(SETTLED_WORK)]
    assert len(settled) == 1
    texts = [message["text"] for message in (settled[0].value or {})["transcript"]]
    assert any("continued" in text and ITEM in text for text in texts)
    assert all(delta.key != worker_record_key(WORK) for delta in deltas)


def test_the_review_wake_names_every_mission_that_proposed_the_contradicted_effect() -> None:
    effect = _effect_record((SETTLED, DISPATCH))

    refs = contradiction_refs(DISPATCH, (EffectReport(effect, effects.CONTRADICTED),))

    # The one wake there is names the reviewing dispatch once and the settled co-proposer beside
    # it, so no mission that proposed the contradiction is left out of it (#1849 F9).
    assert refs == (DISPATCH, SETTLED, COMMAND)
