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
from ppma.core.records import dispatch_key
from ppma.core.workers.keys import worker_record_key
from ppma.core.workers.model import (
    MessageKind,
    Partition,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

SPACE = "personal"
NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
WORK = "code://github/acme/notes/issues/1"
DISPATCH = "d-running"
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


async def _store(*, running: str | None) -> InMemoryStateStore:
    """An effect of ``DISPATCH``, and its Worker running that dispatch or done with it."""
    store = InMemoryStateStore(clock=lambda: NOW)
    effect = effects.Effect(
        command_id=COMMAND,
        target="notes",
        type="notes.add_block",
        proposed_by=(DISPATCH,),
        issued_at=NOW,
        window_ends_at=NOW + effects.EFFECT_WINDOW,
        item_ids=(ITEM,),
    )
    worker = WorkerRecord(
        key=WORK,
        partition=Partition(space=SPACE, engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=0,
        status=WorkerStatus.RUNNING if running is not None else WorkerStatus.IDLE,
        running=running,
        created_at=NOW,
        last_input_at=NOW,
    )
    await store.commit(
        SPACE,
        (
            StateChange(key=effects.effect_key(COMMAND), value=effect.model_dump(mode="json")),
            StateChange(
                key=dispatch_key(DISPATCH),
                value={
                    "goal": "check the plan",
                    "budget": {"max_wall_seconds": 300},
                    "work": WORK,
                },
            ),
            StateChange(key=worker_record_key(WORK), value=worker.model_dump(mode="json")),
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
