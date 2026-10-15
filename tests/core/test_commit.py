"""Tests for ``ppma.core.commit`` — the sole commit authority (invariant 3).

Runs against the in-memory storage adapters (``ppma.storage.adapters.memory``): one
``asyncio.run`` drives each async scenario. Every scenario builds fresh, isolated stores so the
per-space locks are created inside the running loop.
"""

import asyncio
import itertools
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from ppma.core import records
from ppma.core.commit import Applied, Committer
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.core.plugins.records import PluginKind
from ppma.hyper_agent.ports.harness import Budget
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma.storage.ports.write import AppendResult
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import ULID_PATTERN
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import StatementOrigin
from ppma_contracts.standard import PPMA_DISPATCH_UPDATED, PPMA_MEMORY_UPDATED

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
_SPACE = "space1"


def _fixed_clock() -> datetime:
    return _NOW


class _MutableClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _ids() -> Callable[[], str]:
    counter = itertools.count()

    def generate() -> str:
        return f"01J{next(counter):023d}"

    return generate


def _fresh() -> tuple[Committer, InMemoryEventLedger, InMemoryStateStore]:
    ledger = InMemoryEventLedger(clock=_fixed_clock)
    state = InMemoryStateStore(clock=_fixed_clock)
    return Committer(ledger, state, clock=_fixed_clock, ids=_ids()), ledger, state


def _message(source_app: str = "notes", type_: str = "notes.page_saved") -> Message:
    return Message(
        id=_ids()(),
        kind=Kind.EVENT,
        type=type_,
        space=_SPACE,
        source=Source(app=source_app, app_version="0.1.0"),
        occurred_at=_NOW,
    )


def _update() -> ActivationDecision:
    return ActivationDecision(
        decision_id="d1",
        kind=DecisionKind.UPDATE_STATE,
        rationale="why",
        basis=(BasisRef(kind="event", ref="m1"),),
        deltas=(
            Delta(
                key="memory/about_me/statements/s1",
                value={
                    "text": "prefers mornings",
                    "origin": "user",
                    "confidence": 1.0,
                    "editable": True,
                },
            ),
        ),
    )


def _noop(reply: str | None = None) -> ActivationDecision:
    return ActivationDecision(
        decision_id="d2",
        kind=DecisionKind.NOOP,
        rationale="noop",
        basis=(BasisRef(kind="event", ref="m2"),),
        reply=reply,
    )


def _command() -> CommandDraft:
    return CommandDraft(
        target="calendar",
        type="calendar.add_block",
        args={"title": "Review Gauss law"},
        confidence=0.95,
        calibrated=False,
        rationale="midterm",
        expires_at=_NOW + timedelta(hours=1),
    )


_COMMAND_DECISION_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M0"


def _command_decision() -> ActivationDecision:
    return ActivationDecision(
        decision_id=_COMMAND_DECISION_ID,
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="why",
        basis=(BasisRef(kind="event", ref="m3"),),
        commands=(_command(),),
    )


def _start_dispatch_decision() -> ActivationDecision:
    return ActivationDecision(
        decision_id="d4",
        kind=DecisionKind.DISPATCH,
        rationale="explore",
        basis=(BasisRef(kind="event", ref="m4"),),
        dispatch=DispatchRequest(
            title="Explore idea",
            goal="Survey prior work",
            completion_criteria=("brief",),
            context=(),
            budget=Budget(max_wall_seconds=600),
        ),
    )


def _event_of_type(events: list[LedgerEntry], type_: str) -> list[LedgerEntry]:
    return [entry for entry in events if entry.message.type == type_]


def test_apply_advances_space_version_by_one() -> None:
    async def scenario() -> tuple[int, int]:
        committer, _, state = _fresh()
        applied = await committer.apply(_SPACE, _update(), trigger="m1")
        return applied.version, await state.version(_SPACE)

    version, state_version = asyncio.run(scenario())
    assert version == 1
    assert state_version == 1


def test_noop_still_records_the_decision() -> None:
    async def scenario() -> StateRecord | None:
        committer, _, state = _fresh()
        await committer.apply(_SPACE, _noop(), trigger="m2")
        return await state.get(_SPACE, records.decision_key("d2"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.value["kind"] == "noop"
    assert record.value["rationale"] == "noop"


def test_calibrated_confidence_replaces_raw_draft_confidence() -> None:
    async def scenario() -> LedgerEntry:
        committer, _, _ = _fresh()
        applied = await committer.apply(
            _SPACE, _command_decision(), trigger="m3", confidences=(0.5,)
        )
        return applied.commands[0]

    entry = asyncio.run(scenario())
    assert entry.message.confidence == 0.5
    assert entry.message.confidence != 0.95


def test_confidences_length_mismatch_raises() -> None:
    async def scenario() -> None:
        committer, _, _ = _fresh()
        with pytest.raises(ValueError, match="calibrated confidences"):
            await committer.apply(_SPACE, _command_decision(), trigger="m3", confidences=())

    asyncio.run(scenario())


def test_memory_updated_emitted_per_touched_view_with_new_version() -> None:
    async def scenario() -> list[LedgerEntry]:
        committer, _, _ = _fresh()
        decision = ActivationDecision(
            decision_id="d5",
            kind=DecisionKind.UPDATE_STATE,
            rationale="why",
            basis=(),
            deltas=(
                Delta(key="memory/about_me/statements/s1", value={"text": "a"}),
                Delta(key="memory/project:thesis/statements/s2", value={"text": "b"}),
            ),
        )
        applied = await committer.apply(_SPACE, decision, trigger="m5")
        return list(applied.events)

    events = asyncio.run(scenario())
    memory = _event_of_type(events, PPMA_MEMORY_UPDATED)
    assert [(e.message.payload["view"], e.message.payload["version"]) for e in memory] == [
        ("about_me", 1),
        ("project:thesis", 1),
    ]


def test_start_dispatch_writes_a_dispatch_record_and_emits_dispatch_updated() -> None:
    async def scenario() -> tuple[list[LedgerEntry], StateRecord | None]:
        committer, _, state = _fresh()
        applied = await committer.apply(
            _SPACE, _start_dispatch_decision(), trigger="m4", dispatch_id="j1", requested_by="notes"
        )
        record = await state.get(_SPACE, records.dispatch_key("j1"))
        return list(applied.events), record

    events, record = asyncio.run(scenario())
    assert record is not None
    assert record.value["status"] == "queued"
    assert record.value["title"] == "Explore idea"
    assert record.value["requested_by"] == "notes"
    dispatches = _event_of_type(events, PPMA_DISPATCH_UPDATED)
    assert len(dispatches) == 1
    assert dispatches[0].message.payload["dispatch_id"] == "j1"
    assert dispatches[0].message.payload["status"] == "queued"
    assert dispatches[0].message.payload["progress"] is None


def test_start_dispatch_requires_a_dispatch_id() -> None:
    async def scenario() -> None:
        committer, _, _ = _fresh()
        with pytest.raises(ValueError, match="dispatch_id"):
            await committer.apply(
                _SPACE, _start_dispatch_decision(), trigger="m4", requested_by="notes"
            )

    asyncio.run(scenario())


def test_start_dispatch_requires_a_requested_by() -> None:
    async def scenario() -> None:
        committer, _, _ = _fresh()
        with pytest.raises(ValueError, match="requested_by"):
            await committer.apply(
                _SPACE, _start_dispatch_decision(), trigger="m4", dispatch_id="j1"
            )

    asyncio.run(scenario())


def test_update_dispatch_rewrites_record_and_emits_dispatch_updated() -> None:
    async def scenario() -> tuple[Applied, StateRecord | None]:
        committer, _, state = _fresh()
        await committer.apply(
            _SPACE, _start_dispatch_decision(), trigger="m4", dispatch_id="j1", requested_by="notes"
        )
        applied = await committer.update_dispatch(
            _SPACE, "j1", status=DispatchStatus.RUNNING, progress=0.5
        )
        record = await state.get(_SPACE, records.dispatch_key("j1"))
        return applied, record

    applied, record = asyncio.run(scenario())
    assert applied.events[0].message.type == PPMA_DISPATCH_UPDATED
    assert applied.events[0].message.payload["status"] == "running"
    assert applied.events[0].message.payload["progress"] == 0.5
    assert record is not None
    assert record.value["status"] == "running"
    assert record.value["progress"] == 0.5
    assert record.value["title"] == "Explore idea"


def test_update_dispatch_unknown_dispatch_raises_keyerror() -> None:
    async def scenario() -> None:
        committer, _, _ = _fresh()
        with pytest.raises(KeyError):
            await committer.update_dispatch(_SPACE, "missing", status=DispatchStatus.RUNNING)

    asyncio.run(scenario())


def test_reply_appends_converse_turn_with_causation_and_correlation() -> None:
    async def scenario() -> list[LedgerEntry]:
        committer, _, _ = _fresh()
        applied = await committer.apply(
            _SPACE,
            _noop(reply="hi there"),
            trigger="m2",
            causation_id="cause1",
            correlation_id="corr1",
        )
        return list(applied.events)

    events = asyncio.run(scenario())
    turns = _event_of_type(events, "converse.turn")
    assert len(turns) == 1
    assert turns[0].message.payload == {"role": "assistant", "text": "hi there"}
    assert turns[0].message.causation_id == "cause1"
    assert turns[0].message.correlation_id == "corr1"


def test_provenance_is_stored_on_committed_records() -> None:
    async def scenario() -> StateRecord | None:
        committer, _, state = _fresh()
        await committer.apply(_SPACE, _update(), trigger="m1")
        return await state.get(_SPACE, records.decision_key("d1"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.provenance.actor == "epistemic.commit"
    assert record.provenance.trigger == "m1"
    assert record.provenance.decision_id == "d1"
    assert record.provenance.basis == ("m1",)


def test_inbound_from_an_app_is_appended() -> None:
    async def scenario() -> AppendResult:
        committer, _, _ = _fresh()
        return await committer.record_inbound(_message())

    result = asyncio.run(scenario())
    assert result.duplicate is False
    assert result.entry.seq == 1


def test_inbound_from_ppma_is_rejected() -> None:
    async def scenario() -> None:
        committer, _, _ = _fresh()
        with pytest.raises(ValueError, match="record_inbound"):
            await committer.record_inbound(_message(source_app="ppma"))

    asyncio.run(scenario())


def test_register_manifest_stores_in_system_space() -> None:
    async def scenario() -> StateRecord:
        committer, _, _ = _fresh()
        return await committer.register_manifest(
            AppManifest(app="notes", version="1.0.0", display_name="Notes")
        )

    record = asyncio.run(scenario())
    assert record.space == records.SYSTEM_SPACE
    assert record.key == records.manifest_key("notes")
    assert record.value["app"] == "notes"
    assert record.value["version"] == "1.0.0"
    assert record.provenance.trigger == "manifest:notes"


def test_retried_apply_reuses_command_ids_and_appends_once() -> None:
    decision = ActivationDecision(
        decision_id=_COMMAND_DECISION_ID,
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="why",
        basis=(BasisRef(kind="event", ref="m3"),),
        commands=(_command(), _command()),
    )

    async def scenario() -> tuple[Applied, Applied, int]:
        committer, ledger, _ = _fresh()
        first = await committer.apply(_SPACE, decision, trigger="m3", confidences=(0.5, 0.5))
        second = await committer.apply(_SPACE, decision, trigger="m3", confidences=(0.5, 0.5))
        return first, second, await ledger.head(_SPACE)

    first, second, head = asyncio.run(scenario())
    first_ids = [entry.message.id for entry in first.commands]
    second_ids = [entry.message.id for entry in second.commands]
    assert first_ids == second_ids
    assert first_ids[0] != first_ids[1]
    assert all(re.fullmatch(ULID_PATTERN, command_id) for command_id in first_ids)
    assert head == 2


def test_view_meta_delta_preserves_stored_title() -> None:
    async def scenario() -> StateRecord | None:
        committer, _, state = _fresh()
        await committer.apply(
            _SPACE,
            ActivationDecision(
                decision_id="d6",
                kind=DecisionKind.UPDATE_STATE,
                rationale="why",
                basis=(),
                deltas=(records.view_meta_delta("about_me", title="Physics"),),
            ),
            trigger="m6",
        )
        await committer.apply(
            _SPACE,
            ActivationDecision(
                decision_id="d7",
                kind=DecisionKind.UPDATE_STATE,
                rationale="why",
                basis=(),
                deltas=(
                    records.statement_delta(
                        "about_me",
                        "s1",
                        text="prefers mornings",
                        origin=StatementOrigin.USER,
                        confidence=1.0,
                    ),
                ),
            ),
            trigger="m7",
        )
        return await state.get(_SPACE, records.view_meta_key("about_me"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.value["title"] == "Physics"


def test_explicit_meta_delta_wins_over_auto_title() -> None:
    async def scenario() -> StateRecord | None:
        committer, _, state = _fresh()
        await committer.apply(
            _SPACE,
            ActivationDecision(
                decision_id="d8",
                kind=DecisionKind.UPDATE_STATE,
                rationale="why",
                basis=(),
                deltas=(records.view_meta_delta("about_me", title="Physics"),),
            ),
            trigger="m8",
        )
        await committer.apply(
            _SPACE,
            ActivationDecision(
                decision_id="d9",
                kind=DecisionKind.UPDATE_STATE,
                rationale="why",
                basis=(),
                deltas=(
                    records.view_meta_delta("about_me", title="Chemistry"),
                    records.statement_delta(
                        "about_me",
                        "s1",
                        text="electrons",
                        origin=StatementOrigin.USER,
                        confidence=1.0,
                    ),
                ),
            ),
            trigger="m9",
        )
        return await state.get(_SPACE, records.view_meta_key("about_me"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.value["title"] == "Chemistry"


def test_start_dispatch_records_created_at() -> None:
    async def scenario() -> StateRecord | None:
        committer, _, state = _fresh()
        await committer.apply(
            _SPACE, _start_dispatch_decision(), trigger="m4", dispatch_id="j1", requested_by="notes"
        )
        return await state.get(_SPACE, records.dispatch_key("j1"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.value["created_at"] == _NOW.isoformat()


def test_update_dispatch_preserves_created_at() -> None:
    t0 = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 10, 9, 13, 0, 0, tzinfo=UTC)

    async def scenario() -> StateRecord | None:
        clock = _MutableClock(t0)
        ledger = InMemoryEventLedger(clock=clock)
        state = InMemoryStateStore(clock=clock)
        committer = Committer(ledger, state, clock=clock, ids=_ids())
        await committer.apply(
            _SPACE, _start_dispatch_decision(), trigger="m4", dispatch_id="j1", requested_by="notes"
        )
        clock.now = t1
        await committer.update_dispatch(_SPACE, "j1", status=DispatchStatus.RUNNING, progress=0.5)
        return await state.get(_SPACE, records.dispatch_key("j1"))

    record = asyncio.run(scenario())
    assert record is not None
    assert record.value["created_at"] == t0.isoformat()
    assert record.value["created_at"] != t1.isoformat()


# ------------------------------------------------------------------ register_plugin (v0 M3)
_MEAL_BODY = {
    "name": "health.meal",
    "namespace": "health",
    "description": "A logged meal with its energy. *Lunch of 1200 kcal.*",
    "identity_hint": ["meal_id"],
    "default_tier": "situation",
    "threshold": 0.6,
}


def test_register_plugin_writes_record_and_node_in_one_commit() -> None:
    async def scenario() -> tuple[StateRecord, int, list[StateRecord]]:
        committer, _, state = _fresh()
        before = await state.version(records.SYSTEM_SPACE)
        record = await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", _MEAL_BODY, registered_by="health"
        )
        after = await state.version(records.SYSTEM_SPACE)
        return record, after - before, list(await state.list(records.SYSTEM_SPACE))

    record, bumps, stored = asyncio.run(scenario())
    assert bumps == 1
    assert record.space == records.SYSTEM_SPACE
    assert record.key == "plugins/categories/health.meal"
    assert record.value["version"] == 1
    assert record.value["body"] == _MEAL_BODY
    assert record.value["registered_by"] == "health"
    assert [item["version"] for item in record.value["history"]] == [1]
    assert record.provenance.trigger == "plugin:category/health.meal"
    assert record.provenance.basis == ("plugin:category/health.meal@1",)
    node = next(s for s in stored if s.key == "skeleton/nodes/plugin:category/health.meal@1")
    assert node.version == record.version
    assert node.provenance == record.provenance
    assert node.value == {
        "node_id": "plugin:category/health.meal@1",
        "kind": "plugin_version",
        "summary": "category health.meal v1 registered by health",
        "at": _NOW.isoformat(),
        "links": [],
        "refs": {
            "kind": "category",
            "name": "health.meal",
            "version": 1,
            "registered_by": "health",
        },
    }


def test_register_plugin_again_bumps_version_and_keeps_every_node() -> None:
    async def scenario() -> tuple[StateRecord, list[str]]:
        committer, _, state = _fresh()
        await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", _MEAL_BODY, registered_by="health"
        )
        revised = {**_MEAL_BODY, "description": "A meal, revised."}
        record = await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", revised, registered_by="health"
        )
        nodes = await state.list(records.SYSTEM_SPACE, prefix="skeleton/nodes/")
        return record, [node.key for node in nodes]

    record, node_keys = asyncio.run(scenario())
    assert record.value["version"] == 2
    assert [item["version"] for item in record.value["history"]] == [1, 2]
    assert record.value["body"]["description"] == "A meal, revised."
    assert node_keys == [
        "skeleton/nodes/plugin:category/health.meal@1",
        "skeleton/nodes/plugin:category/health.meal@2",
    ]


def test_register_plugin_refuses_an_invalid_registration_without_writing() -> None:
    async def scenario() -> tuple[str, int]:
        committer, _, state = _fresh()
        await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", _MEAL_BODY, registered_by="health"
        )
        version = await state.version(records.SYSTEM_SPACE)
        try:
            await committer.register_plugin(
                PluginKind.CATEGORY, "health.meal", _MEAL_BODY, registered_by="diet"
            )
        except ValueError as exc:
            return str(exc), await state.version(records.SYSTEM_SPACE) - version
        raise AssertionError("expected a ValueError")

    message, bumps = asyncio.run(scenario())
    assert bumps == 0
    assert message.startswith("cannot register category 'health.meal': ")
    assert "registered by 'health', not 'diet'" in message
