"""#405: the early Commander wake, over the real Core and with no Runtime.

The Runtime's ordering guarantee is one of *submission*, not of execution: the surface change that
runs the early wake is queued before the continuation, and the continuation's own commit queues the
wake that follows the finished ingestion. Driving ``Core.handle`` in that order is the honest way to
pin it, and it needs no lane, no wall clock and no model.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FAST, FixedCalibrator
from ppma.core.commander.plan_check import PLAN_CHECK_PREFIX
from ppma.core.commander.work import WORK_PREFIX, WorkRecord, work_key
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.decisions import BasisRef
from ppma.core.facade import EpistemicCore
from ppma.core.facade.wake import WakeInput
from ppma.core.ingestor import progress as ingest_progress
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.surface.entry import Claim, Entry, EventSource, Origin, Tier, Times
from ppma.core.triggers import (
    BACKGROUND,
    SURFACE_TRIGGER_PREFIXES,
    ContinuationTrigger,
    EventTrigger,
    SurfaceChangedTrigger,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import IMPORT_STARTED, UI_DELIVER_BRIEF, UI_NOTIFY, USER_CORRECTION

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
SPACE = "space1"
DIET = "diet"
FAST_PRIOR = 0.05
"""The early prior the calibrator holds; the ordinary one is 0.5, so the two are distinguishable."""

DIET_MANIFEST = AppManifest(
    app=DIET,
    version="1.0.0",
    display_name="Diet",
    tools=(
        ToolDecl(
            name="diet.log_meal",
            description="Log a meal.",
            input_schema={"type": "object", "properties": {"kcal": {"type": "integer"}}},
            effect=ToolEffect.CREATE,
            reversible=True,
        ),
    ),
)

GATE = {
    "verdict": "digest",
    "categories": ["fact"],
    "reason": "the user just logged a meal and is waiting",
    "fast": True,
}
EXTRACT = {
    "records": [{"category": "fact", "text": "Lunch of 1200 kcal", "data": {}, "asserted": False}],
    "other_categories": [],
}
JURISDICTION = {
    "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 0.7}, "reason": "new"}],
    "deviations": [],
}
INTAKE = {
    "records": [{"category": "fact", "text": "That was not lunch", "data": {}, "asserted": False}],
    "other_categories": [],
    "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 0.7}, "reason": "new"}],
    "deviations": [],
}
"""The one ``ingest.intake`` answer a user event's ingestion asks for (#858)."""


def _meal() -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="diet.meal_logged",
        space=SPACE,
        source=Source(app=DIET, app_version="0.1.0"),
        occurred_at=NOW,
        payload={"kcal": 1200, "meal": "lunch"},
    )


def _decide(*commands: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "review": "The user logged a meal.",
        "commands": [dict(command) for command in commands],
        "dispatch": extra.get("dispatch"),
        "plans": list(extra.get("plans") or []),
        "unmet": [],
        "silence": None,
    }


def _command(type_: str, args: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "target": DIET,
        "type": type_,
        "args": dict(args),
        "about": [],
        "premises": [],
        "confidence": 0.9,
        "reason": "the user is waiting",
        "expires_at": None,
    }


NOTIFY = _command(UI_NOTIFY, {"title": "Meal logged", "body": "Logged.", "severity": "info"})
"""The one ``ui.notify`` the early wake issues, and the one a later wake must not repeat."""


@dataclass
class Built:
    """A real Core over in-memory stores, plus handles on what it wrote."""

    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    committer: Committer
    agent: FakeAgent


async def _build(script: Mapping[str, Any], *, fast: bool = True) -> Built:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    agent = FakeAgent(script, clock=lambda: NOW)
    core = _core(ledger, state, committer, agent, fast=fast)
    await core.register_manifest(DIET_MANIFEST)
    return Built(core=core, ledger=ledger, state=state, committer=committer, agent=agent)


def _core(
    ledger: InMemoryEventLedger,
    state: InMemoryStateStore,
    committer: Committer,
    agent: FakeAgent,
    *,
    fast: bool,
) -> EpistemicCore:
    return wire_core(
        committer,
        state,
        ledger,
        agent,
        calibrator=FixedCalibrator(default=0.5, fast=FAST_PRIOR),
        clock=lambda: NOW,
        ids=new_ulid,
        fast_events=fast,
    ).core


def _restart(built: Built) -> EpistemicCore:
    """A new Core over the same stores, as a restart builds: the same state, no memory."""
    return _core(built.ledger, built.state, built.committer, built.agent, fast=True)


async def _handle(built: Built, message: Message) -> Handled:
    ingested = await built.core.ingest(message)
    return await built.core.handle(EventTrigger(SPACE, ingested.entry.seq, message), BACKGROUND)


async def _wake(built: Built, handled: Handled, message: Message) -> Handled | None:
    """The surface change the Runtime queues for ``handled``'s own commit (rule 5)."""
    changed = tuple(
        delta.key
        for delta in handled.decision.deltas
        if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
    )
    return await built.core.handle(
        SurfaceChangedTrigger(SPACE, changed, NOW, handled.applied.version, (message.id,)),
        BACKGROUND,
    )


async def _continue(built: Built, handled: Handled) -> Handled:
    """The continuation the Runtime queues for the trigger ``handled`` owes (exactly one)."""
    (owed,) = handled.owed
    return await built.core.handle(owed, BACKGROUND)


async def _progress(built: Built, event_id: str) -> ingest_progress.IngestProgress:
    record = await built.state.get(SPACE, ingest_progress.progress_key(event_id))
    assert record is not None, "every handled event leaves a durable progress record"
    found = ingest_progress.parse(record.value)
    assert found is not None
    return found


async def _records(built: Built, prefix: str) -> list[Any]:
    return list(await built.state.list(SPACE, prefix=prefix))


async def _seed(built: Built, key: str, value: Any) -> None:
    await built.state.commit(
        SPACE,
        (StateChange(key=key, value=value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


def _tasks(built: Built) -> list[str]:
    return [request.task for request in built.agent.requests]


FAST_SCRIPT = {
    "ingest.gate": GATE,
    "ingest.extract": EXTRACT,
    "ingest.jurisdiction": JURISDICTION,
    "command.decide": _decide(NOTIFY),
}
"""The whole fast path on the fake agent: a gate that asks for an early wake, and one notice."""


# ------------------------------------------------------- the gate, the wake, the continuation


async def test_the_gate_reaches_the_commander_before_the_event_is_extracted() -> None:
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)

    assert _tasks(built) == ["ingest.gate"], "the content is not read before the early wake"
    assert handled.owed == (ContinuationTrigger(space=SPACE, event_id=message.id),)
    progress = await _progress(built, message.id)
    assert progress.gate is not None
    assert (progress.gate.verdict, progress.gate.categories) == ("digest", ("fact",))
    assert progress.gate.reason == GATE["reason"]
    assert progress.early is not None
    assert progress.early.decision_id == handled.decision.decision_id, "the early wake's decision"
    assert progress.ingestion is not None
    assert progress.ingestion.status == ingest_progress.PENDING
    assert progress.owed() is True
    wakes = await _records(built, "surface/wake/")
    assert [record.value["kinds"] for record in wakes] == [[ingest_progress.FAST_WAKE]]
    assert wakes[0].value["events"] == [message.id], "the receipts need the event id (§3)"
    assert await _records(built, "surface/entries/") == [], "nothing reached the surface"

    assert await _wake(built, handled, message) is not None
    assert _tasks(built) == ["ingest.gate", "command.decide"], "still nothing extracted"
    assert await _records(built, "surface/wake/") == [], "the early wake consumed its record"


async def test_the_early_wake_answers_with_the_fast_prior_and_says_which_phase_it_was() -> None:
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)
    wake = await _wake(built, handled, message)
    assert wake is not None

    (stored,) = await _records(built, "commands/")
    assert stored.value["type"] == UI_NOTIFY
    assert stored.value["confidence"] == 0.9, "the raw number stays internal"
    assert stored.value["calibrated"] is False
    (work,) = await _records(built, "surface/work/")
    assert work.value["phase"] == FAST, "the next wake reads what this one was decided on"
    ledger = [
        entry for entry in await built.ledger.read(SPACE) if entry.message.kind is Kind.COMMAND
    ]
    assert [entry.message.confidence for entry in ledger] == [FAST_PRIOR], "the fast prior"
    assert BasisRef("phase", FAST) in wake.decision.basis


async def test_the_continuation_finishes_the_ingestion_and_keeps_the_early_branch() -> None:
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)
    await _continue(built, handled)

    assert _tasks(built) == [
        "ingest.gate",
        "command.decide",
        "ingest.extract",
        "ingest.jurisdiction",
    ]
    done = await _progress(built, message.id)
    assert done.ingestion is not None
    assert done.ingestion.status == ingest_progress.COMMITTED
    assert done.owed() is False
    assert done.early is not None, "the early branch is not overwritten by the continuation"
    assert done.early.status == "taken"
    assert done.gate is not None
    assert done.gate.categories == ("fact",)
    assert len(await _records(built, "surface/entries/")) == 1
    assert [record.value["kinds"] for record in await _records(built, "surface/wake/")] == [
        ["surface_change"]
    ], "the wake after the ingestion is an ordinary one"


async def test_the_wake_after_the_ingestion_withholds_the_duplicate_the_early_wake_issued() -> None:
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)
    (early,) = await _records(built, "commands/")

    after = await _continue(built, handled)
    again = await _wake(built, after, message)
    assert again is not None
    assert len(await _records(built, "commands/")) == 1, "the same effect, told once"
    assert "already issued for this event" in again.decision.rationale
    assert early.value["command_id"] in again.decision.rationale
    assert len(await _records(built, f"receipts/{message.id}/")) == 1


async def test_a_wake_forced_fast_with_no_due_record_asks_instead_of_raising() -> None:
    """#405 F1: the phase can be forced to FAST by an owed ingestion alone, with no wake record
    due — the work record's own events carry it. The 30-second budget is measured from a wake
    record, so with none it must fall back to the default ask rather than raise on an empty
    ``min`` and abandon the trigger."""
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)
    assert await _records(built, "surface/wake/") == [], "the early wake record is consumed"
    (work,) = await _records(built, "surface/work/")

    progress = await _progress(built, message.id)
    assert progress.owed(), "the phase is forced FAST by the owed ingestion, not by a record"

    reviewed = await built.core._wake.run(
        SPACE,
        trigger="test",
        extra=WakeInput(kinds=("plan_step",), refs=(work.value["id"],)),
    )
    assert reviewed is not None, "the wake asks instead of raising on an empty deadline"
    built = await _build(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.jurisdiction": JURISDICTION,
            "command.decide": _decide(
                NOTIFY,
                _command("diet.log_meal", {"kcal": 1200}),
                _command(UI_DELIVER_BRIEF, {"title": "Your day", "body_markdown": "..."}),
                dispatch={
                    "goal": "Look into the meal",
                    "context": "",
                    "tools": [],
                    "about": [],
                    "deadline": (NOW + timedelta(hours=1)).isoformat(),
                },
                plans=[
                    {
                        "op": "install",
                        "plan_id": "bedtime",
                        "about": [],
                        "ends": None,
                        "steps": [
                            {
                                "step_id": "s1",
                                "kind": "review",
                                "at": (NOW + timedelta(hours=2)).isoformat(),
                                "question": "How did it go?",
                            }
                        ],
                    }
                ],
            ),
        }
    )
    message = _meal()
    handled = await _handle(built, message)
    wake = await _wake(built, handled, message)
    assert wake is not None

    rationale = wake.decision.rationale
    assert "declared effect: create" in rationale, "a mutation names the effect it declared"
    assert "waits for the wake after the ingestion" in rationale, UI_DELIVER_BRIEF
    assert "a plan cannot be installed before the event is read" in rationale
    assert "a mission cannot be dispatched before the event is read" in rationale
    assert len(await _records(built, "commands/")) == 1, "only the notice went out"
    assert await _records(built, "dispatches/") == []
    assert await _records(built, "surface/plans/") == []


async def test_a_wake_forced_fast_leaves_the_plan_check_for_the_wake_after_it() -> None:
    """#909: a wake forced FAST may install no plan, so it neither shows nor marks the plan
    check's gaps; an uncovered commitment it names stays due for the wake after the ingestion."""
    built = await _build(FAST_SCRIPT)
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)
    (work,) = await _records(built, "surface/work/")
    assert (await _progress(built, message.id)).owed(), "the next wake is forced FAST"
    commitment = Entry(
        entry_id="e909",
        category="commitment",
        claim=Claim(text="Call my mother tomorrow evening"),
        origin=Origin.USER,
        confidence=1.0,
        tier=Tier.SITUATION,
        until=NOW + timedelta(days=1),
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
    )
    await _seed(built, entry_key("e909"), commitment.model_dump(mode="json"))

    reviewed = await built.core._wake.run(
        SPACE,
        trigger="test",
        extra=WakeInput(kinds=("surface_change",), refs=(work.value["id"], "e909")),
    )

    assert reviewed is not None
    asked = [request for request in built.agent.requests if request.task == "command.decide"][-1]
    assert "must_answer" not in json.dumps([block.content for block in asked.context])
    assert await _records(built, PLAN_CHECK_PREFIX) == [], "no marker: the gap is still due"
    kinds = [record.value.get("kinds") for record in await _records(built, "surface/wake/")]
    assert ["plan_check"] not in kinds, "no plan_check wake from an early wake"


# ------------------------------------------------------- what never stops at the gate


async def test_a_normal_wake_issues_an_exact_duplicate_under_no_flag() -> None:
    """#405 F4: with the feature off the default path is unchanged — a decision naming the same
    effect twice issues both, exactly as it did before receipts existed."""
    built = await _build({**FAST_SCRIPT, "command.decide": _decide(NOTIFY, NOTIFY)}, fast=False)
    message = _meal()
    handled = await _handle(built, message)
    wake = await _wake(built, handled, message)
    assert wake is not None
    assert len(await _records(built, "commands/")) == 2


async def test_a_repeated_draft_keeps_its_own_slot_in_the_alignment() -> None:
    """#405 F5: the two commands of a repeated draft take one slot each. ``nodes`` aligns the ids
    with the proposal's drafts, and the alignment is rebuilt from the *filtered* drafts: asking a
    list for the first *equal* draft gives one slot to both, so the second command kept no node."""
    built = await _build({**FAST_SCRIPT, "command.decide": _decide(NOTIFY, NOTIFY)}, fast=False)
    message = _meal()
    handled = await _handle(built, message)
    wake = await _wake(built, handled, message)
    assert wake is not None
    commands = [
        record.key.removeprefix("commands/") for record in await _records(built, "commands/")
    ]
    nodes = {record.key for record in await _records(built, "skeleton/nodes/")}
    assert len(commands) == 2
    assert {f"skeleton/nodes/{command_id}" for command_id in commands} <= nodes


async def test_an_open_record_the_wake_is_not_about_lends_no_sources() -> None:
    """#405 F6: a record's ``event_sources`` are the sources of its own events. Every open record
    the Commander merely *saw* used to be copied onto it as well, so a later wake about it counted
    flows from events that never informed this decision and rule 13 could withhold commands that
    are fine — the widening ``answer_sources`` was scoped against."""
    built = await _build({**FAST_SCRIPT, "command.decide": _decide(NOTIFY)}, fast=False)
    await _seed(
        built,
        work_key("elsewhere"),
        WorkRecord(
            kind="command",
            id="elsewhere",
            target="health",
            type=UI_NOTIFY,
            title="ui.notify to health",
            issued_at=NOW,
            event_sources=(EventSource(app="health", type="health.metric"),),
        ).model_dump(mode="json"),
    )
    message = _meal()
    handled = await _handle(built, message)
    wake = await _wake(built, handled, message)
    assert wake is not None
    issued = [
        WorkRecord.model_validate(record.value)
        for record in await _records(built, WORK_PREFIX)
        if record.key != work_key("elsewhere")
    ]
    assert len(issued) == 1, "the wake issued the notice"
    assert issued[0].event_sources == (), "the opened record lent the notice its health source"


async def test_a_user_event_never_stops_at_the_gate() -> None:
    built = await _build(
        {
            "ingest.intake": INTAKE,
            "command.decide": _decide(NOTIFY),
        }
    )
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=USER_CORRECTION,
        space=SPACE,
        source=Source(app=DIET, app_version="0.1.0"),
        occurred_at=NOW,
        payload={"text": "That was not lunch"},
    )
    handled = await _handle(built, message)

    assert "ingest.gate" not in _tasks(built), "spec §14 rule 1: a user event is never noise"
    assert "ingest.intake" in _tasks(built), "the user's words are read in one ask (#858)"
    assert handled.owed == ()
    progress = await _progress(built, message.id)
    assert progress.gate is None
    assert progress.early is None
    assert progress.ingestion is not None
    assert progress.ingestion.status == ingest_progress.COMMITTED


async def test_an_import_session_owes_no_continuation() -> None:
    built = await _build({})
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=IMPORT_STARTED,
        space=SPACE,
        source=Source(app=DIET, app_version="0.1.0"),
        occurred_at=NOW,
        payload={"import_id": "imp1", "source": "diet history"},
    )
    handled = await _handle(built, message)

    assert handled.owed == ()
    assert await _records(built, ingest_progress.INGEST_PREFIX) == [], "no event was ingested"


async def test_the_setting_off_leaves_the_same_verdict_a_digest_verdict() -> None:
    built = await _build(FAST_SCRIPT, fast=False)
    message = _meal()
    handled = await _handle(built, message)

    assert _tasks(built) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    assert handled.owed == ()
    progress = await _progress(built, message.id)
    # ADR-0042: the verdict is on record (the filter tally counts it), but nothing resumes it.
    assert progress.gate is not None
    assert progress.gate.verdict == "digest"
    assert not ingest_progress.resumable(progress)
    assert progress.early is None
    assert progress.ingestion is not None
    assert progress.ingestion.status == ingest_progress.COMMITTED


# ------------------------------------------------------- what a restart owes


async def test_a_restart_owes_the_continuation_and_never_asks_the_gate_again() -> None:
    built = await _build(FAST_SCRIPT)
    message = _meal()
    await _handle(built, message)

    restarted = _restart(built)
    await restarted.start()
    assert await restarted.unhandled(SPACE) == [], "the gate is never asked twice for one event"
    assert [trigger.event_id for trigger in await restarted.owed_continuations(SPACE)] == [
        message.id
    ]
    assert [trigger.space for trigger in await restarted.owed_continuations(SPACE)] == [SPACE]


async def test_a_continuation_a_transient_failure_interrupted_is_still_owed() -> None:
    built = await _build({**FAST_SCRIPT, "ingest.extract": TransientInferenceError("timed out")})
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)

    # The lane retries a transient failure; the record must still say the ingestion is unfinished.
    with pytest.raises(TransientInferenceError):
        await _continue(built, handled)

    pending = await _progress(built, message.id)
    assert pending.ingestion is not None
    assert pending.ingestion.status == ingest_progress.PENDING
    assert pending.owed() is True
    assert [trigger.event_id for trigger in await _restart(built).owed_continuations(SPACE)] == [
        message.id
    ]


async def test_a_continuation_that_fails_for_good_is_recorded_and_no_longer_owed() -> None:
    built = await _build({**FAST_SCRIPT, "ingest.jurisdiction": "not an answer"})
    message = _meal()
    handled = await _handle(built, message)
    await _wake(built, handled, message)
    after = await _continue(built, handled)

    failed = await _progress(built, message.id)
    assert failed.ingestion is not None
    assert failed.ingestion.status == ingest_progress.FAILED
    assert failed.owed() is False, "a recorded failure is not owed again and again (rule 11)"
    assert failed.ingestion.reason.startswith("ingest.jurisdiction:"), "the stage that failed"
    assert "could not decide on" in after.decision.rationale
    assert await _restart(built).owed_continuations(SPACE) == []


async def test_a_noise_checkpoint_owes_nothing() -> None:
    """The guard for a record the fast branch cannot write: the gate called the event noise."""
    built = await _build(FAST_SCRIPT)
    message = _meal()
    await built.core.ingest(message)
    await _seed(
        built,
        ingest_progress.progress_key(message.id),
        ingest_progress.IngestProgress(
            event_id=message.id,
            at=NOW,
            gate=ingest_progress.GateCheckpoint(verdict="noise", reason="a routine reading"),
            early=ingest_progress.EarlyWake(decision_id="d0", status="taken"),
            ingestion=ingest_progress.Ingestion(status=ingest_progress.PENDING),
        ).model_dump(mode="json"),
    )
    handled = await built.core.handle(
        ContinuationTrigger(space=SPACE, event_id=message.id), BACKGROUND
    )

    assert handled.decision.kind.value == "noop"
    assert "nothing is owed" in handled.decision.rationale
    assert _tasks(built) == [], "no model was asked"
    # And recovery does not owe it either: a record the fast branch could not have written must
    # not pin its event out of the ordinary re-route path (#405 §2).
    assert await _restart(built).owed_continuations(SPACE) == []
