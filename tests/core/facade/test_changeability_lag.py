"""#1123: the newest ``writable`` report wins, even while intake lags behind the ledger.

On 2026-10-22 EventKit reported the user's Gmail tennis event ``writable: false`` and, a minute
later, ``writable: true`` (the #1094 write switch back on). The background lane took the second
report in six minutes late, and the Commander, waking in between, still read the entry as
read-only: it added a copy into PPMA's calendar instead of moving the original. The fact is typed
on the event, so the Core applies the newest report it has received to what the Commander reads,
not only the newest one intake has reached.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander import call
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.facade import EpistemicCore
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.render import render_surface
from ppma.core.triggers import (
    BACKGROUND,
    SURFACE_TRIGGER_PREFIXES,
    EventTrigger,
    SurfaceChangedTrigger,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 22, 6, 16, tzinfo=UTC)
SPACE = "space1"
EVENTKIT = "eventkit"
ADD = "eventkit.add_block"
MOVE = "eventkit.move_block"
ITEM = "gmail-tennis-1"


def _tool(name: str, effect: ToolEffect) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=name,
        input_schema={"type": "object", "properties": {}},
        effect=effect,
        reversible=True,
    )


EVENTKIT_MANIFEST = AppManifest(
    app=EVENTKIT,
    version="1.0.0",
    display_name="Calendar & Reminders",
    tools=(_tool(ADD, ToolEffect.CREATE), _tool(MOVE, ToolEffect.UPDATE)),
)

MOVE_TENNIS = {
    "target": EVENTKIT,
    "type": MOVE,
    "args": {"id": ITEM, "start": "2026-10-22T09:30:00Z", "end": "2026-10-22T10:30:00Z"},
    "about": [],
    "premises": [],
    "confidence": 0.9,
    "reason": "tennis gives way to the 16:30 meeting",
    "expires_at": None,
}

SCRIPT = {
    "ingest.gate": {"verdict": "digest", "categories": ["commitment"], "reason": "tennis"},
    "ingest.extract": {
        "records": [
            {
                "category": "commitment",
                "text": "Tennis with friends at 16:30",
                "data": {"id": ITEM},
                "asserted": False,
            }
        ],
        "other_categories": [],
    },
    "ingest.jurisdiction": {
        "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 0.9}, "reason": "new"}],
        "deviations": [],
    },
    "command.decide": {
        "review": "Tennis clashes with the meeting.",
        "commands": [MOVE_TENNIS],
        "dispatch": None,
        "plans": [],
        "unmet": [],
        "silence": None,
    },
}


def _report(writable: bool, at: datetime) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="eventkit.event_changed",
        space=SPACE,
        source=Source(app=EVENTKIT, app_version="0.1.0"),
        occurred_at=at,
        payload={
            "id": ITEM,
            "title": "Tennis with friends",
            "calendar": "jianyu@example.com",
            "start": "2026-10-22T08:30:00Z",
            "end": "2026-10-22T09:30:00Z",
            "ppma": False,
            "writable": writable,
        },
    )


@dataclass
class Built:
    core: EpistemicCore
    state: InMemoryStateStore
    committer: Committer


async def _build() -> Built:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    core = wire_core(
        committer,
        state,
        ledger,
        FakeAgent(SCRIPT, clock=lambda: NOW),
        calibrator=FixedCalibrator(default=0.5),
        clock=lambda: NOW,
        ids=new_ulid,
    ).core
    await core.register_manifest(EVENTKIT_MANIFEST)
    return Built(core=core, state=state, committer=committer)


async def _handle(built: Built, message: Message) -> Handled:
    ingested = await built.core.ingest(message)
    return await built.core.handle(EventTrigger(SPACE, ingested.entry.seq, message), BACKGROUND)


async def _wake(built: Built, handled: Handled, message: Message) -> Handled | None:
    changed = tuple(
        delta.key
        for delta in handled.decision.deltas
        if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
    )
    return await built.core.handle(
        SurfaceChangedTrigger(SPACE, changed, NOW, handled.applied.version, (message.id,)),
        BACKGROUND,
    )


async def _tennis(built: Built, handled: Handled) -> Mapping[str, Any]:
    (key,) = (delta.key for delta in handled.decision.deltas if delta.key.startswith(entry_key("")))
    record = await built.state.get(SPACE, key)
    assert record is not None
    return record.value


async def test_a_writable_report_still_in_the_queue_lets_the_commander_move_the_original() -> None:
    built = await _build()
    read_only = _report(False, NOW)
    handled = await _handle(built, read_only)
    tennis = await _tennis(built, handled)
    assert tennis["claim"]["data"]["changeable"] is False

    # The switch goes back on: the report is on the ledger, intake has not reached it yet.
    await built.core.ingest(_report(True, NOW + timedelta(minutes=1)))

    woken = await _wake(built, handled, read_only)
    assert woken is not None
    commands = [(draft.target, draft.type) for draft in woken.decision.commands]
    assert commands == [(EVENTKIT, MOVE)]
    unmet = [ref.note or "" for ref in woken.decision.basis if ref.kind == "unmet"]
    assert not any("not change it" in note for note in unmet)


async def test_the_newest_read_only_report_still_wins_over_an_older_writable_one() -> None:
    """The overlay is the newest report, not a one-way unlock."""
    built = await _build()
    first = _report(True, NOW)
    handled = await _handle(built, first)
    await built.core.ingest(_report(False, NOW + timedelta(minutes=1)))

    woken = await _wake(built, handled, first)
    assert woken is not None
    assert [draft.type for draft in woken.decision.commands] == []
    unmet = [ref.note or "" for ref in woken.decision.basis if ref.kind == "unmet"]
    assert any("not change it" in note for note in unmet)


async def test_the_surface_the_model_reads_carries_the_newest_report_too() -> None:
    """A35's render half: the text the model reads says read-only before intake catches up.

    The tests around this one pin the *commit basis* - a decision refuses the move once the ledger
    holds a newer read-only report. They say nothing about the surface, which is the other half of
    the row: a model that reads ``changeable: true`` asks for a change the guard then refuses, and
    the refusal looks arbitrary from the outside. What the render must carry is the same dependency
    the guard does, and it carries it in three places at once - the handle's flag, the claim's
    ``data.changeable`` and the claim's own sentence - so a bug that moves one and not the others
    would hand the model a self-contradicting line. All three are asserted here.
    """
    built = await _build()
    first = _report(True, NOW)
    handled = await _handle(built, first)
    await built.core.ingest(_report(False, NOW + timedelta(minutes=1)))

    stored = await _tennis(built, handled)
    assert [held["changeable"] for held in stored["handles"]] == [True], (
        "the stored entry still says writable: intake has not reached the newer report"
    )
    assert "changeable" not in stored["claim"]["data"]

    view = await call.view(built.state, PluginRegistry(built.state), SPACE)
    (line,) = json.loads(render_surface(view.external, view.open_work))

    assert [shown["changeable"] for shown in line["handles"]] == [False], (
        "the handle the model reads carries the newest report, not the stored one"
    )
    assert line["data"]["changeable"] is False, (
        "the claim's own data says so too, so neither carrier can disagree with the other"
    )
    assert "PPMA can read it but not change it" in line["text"], (
        "and the sentence the model reasons over says it in words"
    )


async def test_the_newest_report_wins_however_many_events_came_after_it() -> None:
    """Review F1: no ledger window; a flood of other events after the report changes nothing."""
    built = await _build()
    read_only = _report(False, NOW)
    handled = await _handle(built, read_only)
    await built.core.ingest(_report(True, NOW + timedelta(minutes=1)))
    for n in range(1100):
        await built.core.ingest(
            Message(
                id=new_ulid(),
                kind=Kind.EVENT,
                type="code.commented",
                space=SPACE,
                source=Source(app="code", app_version="0.1.0"),
                occurred_at=NOW + timedelta(minutes=2),
                payload={"n": n},
            )
        )

    woken = await _wake(built, handled, read_only)
    assert woken is not None
    assert [draft.type for draft in woken.decision.commands] == [MOVE]


async def test_intake_repairs_a_record_a_failed_receipt_write_left_out() -> None:
    """Review F14: the view never keeps trusting an older record the newest report missed."""
    from ppma.core import changeability
    from ppma.core.records import SYSTEM_SPACE

    built = await _build()
    first = _report(True, NOW)
    await _handle(built, first)

    real = built.committer.commit_system

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("state store down")

    built.committer.commit_system = broken  # type: ignore[method-assign]  # one failed write
    read_only = _report(False, NOW + timedelta(minutes=1))
    ingested = await built.core.ingest(read_only)
    built.committer.commit_system = real  # type: ignore[method-assign]  # the store is back

    key = changeability.record_key(SPACE, EVENTKIT, ITEM)
    stale = await built.state.get(SYSTEM_SPACE, key)
    assert stale is not None
    assert stale.value["writable"] is True

    handled = await built.core.handle(
        EventTrigger(SPACE, ingested.entry.seq, read_only), BACKGROUND
    )
    repaired = await built.state.get(SYSTEM_SPACE, key)
    assert repaired is not None
    assert repaired.value["writable"] is False

    woken = await _wake(built, handled, read_only)
    assert woken is not None
    assert [draft.type for draft in woken.decision.commands] == []
