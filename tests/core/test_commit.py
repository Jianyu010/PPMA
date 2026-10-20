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
from ppma.core.commit import (
    ASK_REFUSALS_PREFIX,
    RECENT_REFUSALS,
    Applied,
    Committer,
    command_id,
    emitted_id,
)
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
    Refusal,
)
from ppma.core.observations import LedgerObserved, Observation, StateObserved
from ppma.core.plugins.records import PluginKind
from ppma.hyper_agent.ports.harness import Budget
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma.storage.ports.write import AppendResult
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import ULID_PATTERN, new_ulid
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
            "version": "1",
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


# ---------------------------------------------------------------- v0 seams (plan §9.2)

_CROCKFORD = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")


def test_command_id_is_public_and_stable() -> None:
    first = command_id(_COMMAND_DECISION_ID, 0)
    assert first == command_id(_COMMAND_DECISION_ID, 0)
    assert first != command_id(_COMMAND_DECISION_ID, 1)
    assert first != command_id(new_ulid(), 0)
    assert _CROCKFORD.fullmatch(first)
    assert first[:10] == _COMMAND_DECISION_ID[:10]

    async def scenario() -> list[str]:
        committer, _, _ = _fresh()
        applied = await committer.apply(
            _SPACE, _command_decision(), trigger="m3", confidences=(0.5,)
        )
        return [entry.message.id for entry in applied.commands]

    assert asyncio.run(scenario()) == [first]


def test_emitted_id_is_deterministic_ulid_shaped_and_distinct_per_trigger_type_index() -> None:
    ref = _COMMAND_DECISION_ID
    same = emitted_id(ref, "ppma.import_progress", 1)
    assert same == emitted_id(ref, "ppma.import_progress", 1)
    assert _CROCKFORD.fullmatch(same)
    assert re.fullmatch(ULID_PATTERN, same)
    assert same[:10] == ref[:10]
    distinct = {
        same,
        emitted_id(ref, "ppma.import_progress", 0),
        emitted_id(ref, "ppma.import_progress"),
        emitted_id(ref, "ppma.import_finished", 1),
        emitted_id(new_ulid(), "ppma.import_progress", 1),
    }
    assert len(distinct) == 4  # index 0 is the default index
    non_ulid = emitted_id("timer:t1", "ppma.memory_updated")
    assert _CROCKFORD.fullmatch(non_ulid)
    assert non_ulid[:10] == "0000000000"
    assert non_ulid != emitted_id("timer:t2", "ppma.memory_updated")


def test_emit_appends_a_targeted_ppma_event_once_per_message_id_and_observes_it() -> None:
    observed: list[Observation] = []
    message_id = emitted_id(_COMMAND_DECISION_ID, "ppma.import_progress", 0)

    async def scenario() -> tuple[LedgerEntry, LedgerEntry, int, list[LedgerEntry]]:
        ledger = InMemoryEventLedger(clock=_fixed_clock)
        state = InMemoryStateStore(clock=_fixed_clock)
        committer = Committer(
            ledger, state, clock=_fixed_clock, ids=_ids(), observe=observed.append
        )
        first = await committer.emit(
            _SPACE,
            "ppma.import_progress",
            {"import_id": "i1", "chunks_done": 1},
            target="megaentrance",
            causation_id="cause1",
            correlation_id="i1",
            message_id=message_id,
        )
        again = await committer.emit(
            _SPACE,
            "ppma.import_progress",
            {"import_id": "i1", "chunks_done": 1},
            target="megaentrance",
            message_id=message_id,
        )
        entries = list(await ledger.read(_SPACE, after=0))
        return first, again, await ledger.head(_SPACE), entries

    first, again, head, entries = asyncio.run(scenario())
    assert first.message.id == message_id
    assert first.message.kind is Kind.EVENT
    assert first.message.type == "ppma.import_progress"
    assert first.message.source.app == "ppma"
    assert first.message.target == "megaentrance"
    assert first.message.payload == {"import_id": "i1", "chunks_done": 1}
    assert first.message.causation_id == "cause1"
    assert first.message.correlation_id == "i1"
    assert again.seq == first.seq
    assert head == 1
    assert [entry.message.id for entry in entries] == [message_id]
    ledger_observed = [item for item in observed if isinstance(item, LedgerObserved)]
    assert [item.entry.message.id for item in ledger_observed] == [message_id]


def test_emit_without_a_message_id_takes_a_fresh_id_each_time() -> None:
    async def scenario() -> tuple[str, str]:
        committer, _, _ = _fresh()
        first = await committer.emit(_SPACE, "ppma.memory_updated", {"view": "about_me"})
        second = await committer.emit(_SPACE, "ppma.memory_updated", {"view": "about_me"})
        return first.message.id, second.message.id

    first, second = asyncio.run(scenario())
    assert first != second


def test_commit_system_writes_system_space_with_provenance_and_refuses_no_deltas() -> None:
    observed: list[Observation] = []

    async def scenario() -> tuple[StateRecord | None, int]:
        ledger = InMemoryEventLedger(clock=_fixed_clock)
        state = InMemoryStateStore(clock=_fixed_clock)
        committer = Committer(
            ledger, state, clock=_fixed_clock, ids=_ids(), observe=observed.append
        )
        with pytest.raises(ValueError, match="at least one delta"):
            await committer.commit_system((), trigger="plugin:verbs/x")
        result = await committer.commit_system(
            (Delta(key="plugins/verbs/x", value={"name": "x"}),),
            trigger="plugin:verbs/x",
            basis=("manifest:notes",),
        )
        assert result.version == 1
        record = await state.get(records.SYSTEM_SPACE, "plugins/verbs/x")
        return record, await state.version(_SPACE)

    record, user_space_version = asyncio.run(scenario())
    assert record is not None
    assert record.space == records.SYSTEM_SPACE
    assert record.value == {"name": "x"}
    assert record.provenance.actor == "epistemic.commit"
    assert record.provenance.trigger == "plugin:verbs/x"
    assert record.provenance.decision_id is None
    assert record.provenance.basis == ("manifest:notes",)
    assert record.provenance.at == _NOW
    assert user_space_version == 0
    state_observed = [item for item in observed if isinstance(item, StateObserved)]
    assert [(item.space, item.version) for item in state_observed] == [(records.SYSTEM_SPACE, 1)]
    assert [change.key for change in state_observed[0].changes] == ["plugins/verbs/x"]


def test_mark_space_writes_the_marker_once_and_never_for_the_system_space() -> None:
    async def scenario() -> tuple[list[StateRecord], int, int]:
        committer, _, state = _fresh()
        await committer.mark_space(_SPACE)
        after_first = await state.version(records.SYSTEM_SPACE)
        await committer.mark_space(_SPACE)
        await committer.mark_space(records.SYSTEM_SPACE)
        marked = list(await state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX))
        return marked, after_first, await state.version(records.SYSTEM_SPACE)

    marked, after_first, after_all = asyncio.run(scenario())
    assert [record.key for record in marked] == [records.space_key(_SPACE)]
    assert marked[0].value == {
        "space": _SPACE,
        "first_commit_at": _NOW.isoformat(),
        "history_version": 1,
        "streams_version": 1,
    }
    assert marked[0].provenance.trigger == f"space:{_SPACE}"
    assert after_first == 1
    assert after_all == 1


def test_apply_stores_about_on_the_command_record_and_empty_by_default() -> None:
    about = ("surface/entries/e1", "surface/entries/e2")
    decision = ActivationDecision(
        decision_id=_COMMAND_DECISION_ID,
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="why",
        basis=(BasisRef(kind="event", ref="m3"),),
        commands=(
            CommandDraft(
                target="calendar",
                type="calendar.add_block",
                args={},
                confidence=0.9,
                calibrated=False,
                rationale="r",
                expires_at=_NOW + timedelta(hours=1),
                about=about,
            ),
            _command(),
        ),
    )

    async def scenario() -> list[StateRecord | None]:
        committer, _, state = _fresh()
        await committer.apply(_SPACE, decision, trigger="m3", confidences=(0.5, 0.5))
        return [
            await state.get(_SPACE, f"commands/{command_id(_COMMAND_DECISION_ID, index)}")
            for index in range(2)
        ]

    first, second = asyncio.run(scenario())
    assert first is not None
    assert second is not None
    assert first.value["about"] == list(about)
    assert second.value["about"] == []


def test_only_the_newest_refusals_are_kept() -> None:
    """#559: committing a refusal also prunes the oldest ``ask_refusals/`` records to 50."""

    async def scenario() -> list[str]:
        committer, _, state = _fresh()
        decisions = [f"01J{index:023d}" for index in range(RECENT_REFUSALS + 5)]
        for decision_id in decisions:
            await committer.record_failure(
                _SPACE,
                decision_id=decision_id,
                trigger=f"trigger:{decision_id}",
                reason="engine not cleared",
                refusal=Refusal(
                    engine="fake", missing=("health",), level="cloud", task="ingest.gate"
                ),
            )
        records = await state.list(_SPACE, prefix=ASK_REFUSALS_PREFIX)
        return [record.key for record in records]

    keys = asyncio.run(scenario())
    assert len(keys) == RECENT_REFUSALS
    assert keys == [
        f"{ASK_REFUSALS_PREFIX}01J{index:023d}" for index in range(5, RECENT_REFUSALS + 5)
    ]


def test_a_refusal_basis_item_has_the_decision_basis_shape() -> None:
    """#559 review F1: a refusal is a ``{kind, ref, note}`` basis item, like every other."""
    from ppma.core.commit import refusal_basis
    from ppma.core.decisions import Refusal

    item = refusal_basis(
        Refusal(engine="codex", missing=("health",), level="cloud", task="ingest.gate")
    )
    assert item == {
        "kind": "refusal",
        "ref": "codex",
        "note": "engine=codex level=cloud missing=health task=ingest.gate",
    }
