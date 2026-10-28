"""A recovered review reads the answers already on record (#1849 F6).

A restart that cut off a mission's review commit leaves its dispatch final and its Worker still
running. The app may already have answered the effect that mission proposed — it can answer while
the mission still runs — so the recovered review reads those answers exactly as the report-time
one does, and holds the outcome instead of accepting it.
"""

import pytest

from ppma.core import effects
from ppma.core.records import dispatch_key
from ppma.core.workers.keys import worker_record_key
from ppma.core.workers.model import (
    MessageKind,
    Partition,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.core.facade.test_fast_wake import NOW, SPACE, Built, _build, _restart

pytestmark = pytest.mark.anyio

WORK = "code://github/acme/notes/issues/1"
DISPATCH = "d-cut-off"
COMMAND = "cmd-1"
ITEM = "blk-1"


def _worker() -> WorkerRecord:
    """The Worker as the cut-off restart leaves it: still running the reviewed dispatch."""
    return WorkerRecord(
        key=WORK,
        partition=Partition(space=SPACE, engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=0,
        status=WorkerStatus.RUNNING,
        running=DISPATCH,
        created_at=NOW,
        last_input_at=NOW,
    )


def _effect() -> effects.Effect:
    """The effect the mission proposed, answered by the app while it still ran."""
    return effects.Effect(
        command_id=COMMAND,
        target="notes",
        type="notes.add_block",
        proposed_by=(DISPATCH,),
        issued_at=NOW,
        window_ends_at=NOW + effects.EFFECT_WINDOW,
        item_ids=(ITEM,),
        verdict=effects.CONTRADICTED,
        evidence=(effects.Evidence(event_id="ev-1", item_id=ITEM, at=NOW, exists=False),),
    )


async def _seed(built: Built) -> None:
    """What a restart finds: a final dispatch, its effect answered, the Worker still running it."""
    await built.committer.mark_space(SPACE)
    await built.state.commit(
        SPACE,
        (
            StateChange(
                key=dispatch_key(DISPATCH),
                value={
                    "status": "completed",
                    "summary": "The plan has no deadline.",
                    "goal": "check the plan",
                    "budget": {"max_wall_seconds": 300},
                    "work": WORK,
                },
            ),
            StateChange(key=effects.effect_key(COMMAND), value=_effect().model_dump(mode="json")),
            StateChange(key=worker_record_key(WORK), value=_worker().model_dump(mode="json")),
        ),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def test_the_recovered_review_holds_the_outcome_the_app_contradicted() -> None:
    built = await _build({})
    await _seed(built)
    restarted = _restart(built)

    await restarted.start()

    record = await built.state.get(SPACE, worker_record_key(WORK))
    assert record is not None
    texts = [str(message["text"]) for message in record.value["transcript"]]
    assert any("held" in text and ITEM in text for text in texts), texts
    wakes = [
        found.value
        for found in await built.state.list(SPACE, prefix="surface/wake/")
        if "effect_contradicted" in found.value.get("kinds", ())
    ]
    assert len(wakes) == 1
