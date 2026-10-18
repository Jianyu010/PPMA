"""Cold history: atomic commits, bounded hot reads/writes, legacy compatibility and audit."""

import json
from collections.abc import Sequence
from typing import Any

import pytest

from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, BasisRef, DecisionKind, Delta, StaleDecision
from ppma.core.history import EVIDENCE, LINKS, evidence_for, externalise, inline_history
from ppma.core.ingestor.surfaces import load_entries
from ppma.core.skeleton.links import node_key, stored_pointed_events
from ppma.core.skeleton.nodes import entry_node
from ppma.core.surface.entry import Entry, Evidence
from ppma.core.surface.primitives import add_evidence
from ppma.core.surface.render import render_entry
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import CommitResult, StateChange
from tests.core.ingestor.helpers import NOW, SPACE, entry
from tests.core.surface.helpers import app_actor


class MeasuredState(InMemoryStateStore):
    """Measure actual read/commit values, not a hand-written estimate of the new layout."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.reads: list[str] = []
        self.written: Sequence[StateChange] = ()

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        self.reads.append(prefix)
        return await super().list(space, prefix=prefix)

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        result = await super().commit(space, changes, provenance, expected_version=expected_version)
        self.written = changes
        return result


def historical(count: int, *, entry_id: str = "e1") -> Entry:
    return entry(
        entry_id,
        evidence=tuple(
            Evidence(event_id=f"event-{i:06}", at=NOW, summary="An observation " + "x" * 128)
            for i in range(count)
        ),
    )


def proposal(item: Entry, decision_id: str, *, version: int | None = None) -> ActivationDecision:
    node = entry_node(item)
    return ActivationDecision(
        decision_id=decision_id,
        kind=DecisionKind.UPDATE_STATE,
        rationale="reinforce an entry",
        basis=(BasisRef("event", "new-event"),),
        expected_version=version,
        deltas=(
            Delta(f"surface/entries/{item.entry_id}", item.model_dump(mode="json")),
            Delta(node_key(item.entry_id), node.model_dump(mode="json")),
        ),
    )


async def measure(count: int) -> dict[str, Any]:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    initial = historical(count)
    await commit.apply(SPACE, proposal(initial, "seed"), trigger="seed")
    state.reads.clear()
    loaded = await load_entries(state, SPACE)
    hot = loaded["e1"]
    assert hot.evidence == ()
    assert hot.evidence_count == count
    assert state.reads == ["surface/entries/"]
    assert render_entry(hot) == render_entry(initial)
    hot_row = await state.get(SPACE, "surface/entries/e1")
    assert hot_row is not None
    read_bytes = len(json.dumps(hot_row.value).encode())
    next_entry = add_evidence(loaded, app_actor(event_id="new-event", when=NOW), "e1", "new")
    await commit.apply(SPACE, proposal(next_entry, "next"), trigger="next")
    assert len([change for change in state.written if change.key.startswith(EVIDENCE)]) == 1
    assert len([change for change in state.written if change.key.startswith(LINKS)]) == 1
    stored = await state.get(SPACE, "surface/entries/e1")
    assert stored is not None
    assert "evidence" not in stored.value
    assert stored.value["evidence_count"] == count + 1
    assert len(await evidence_for(state, SPACE, Entry.model_validate(stored.value))) == count + 1
    assert len(await state.list(SPACE, prefix=LINKS)) == count + 1
    hot_node = await state.get(SPACE, "skeleton/nodes/e1")
    assert hot_node is not None
    assert "links" not in hot_node.value
    return {
        "historical_replicas": count,
        "hot_read_bytes": read_bytes,
        "reinforcement_write_bytes": sum(
            len(json.dumps(change.value).encode()) for change in state.written
        ),
        "reinforcement_record_writes": len(state.written),
        "legacy_entry_bytes": len(
            json.dumps(initial.model_dump(mode="json", exclude={"evidence_count"})).encode()
        ),
    }


@pytest.mark.anyio
async def test_hot_read_and_reinforcement_payload_do_not_grow_with_history() -> None:
    small, large = await measure(10), await measure(2000)
    assert large["legacy_entry_bytes"] > small["legacy_entry_bytes"] * 100
    assert large["hot_read_bytes"] < small["hot_read_bytes"] + 16
    assert large["reinforcement_write_bytes"] < small["reinforcement_write_bytes"] + 16
    assert large["reinforcement_record_writes"] == small["reinforcement_record_writes"]


@pytest.mark.anyio
async def test_stale_commit_leaves_no_partial_evidence_or_links() -> None:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    await commit.apply(SPACE, proposal(historical(1), "seed"), trigger="seed")
    before = await state.list(SPACE)
    with pytest.raises(StaleDecision):
        await commit.apply(SPACE, proposal(historical(2), "conflict", version=0), trigger="event")
    assert await state.list(SPACE) == before


@pytest.mark.anyio
async def test_replayed_edge_is_not_rewritten_and_evidence_stays_auditable() -> None:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    item = historical(2)
    await commit.apply(SPACE, proposal(item, "first"), trigger="seed")
    links_before = await state.list(SPACE, prefix=LINKS)
    await commit.apply(SPACE, proposal(item, "again"), trigger="seed")
    assert await state.list(SPACE, prefix=LINKS) == links_before
    assert not any(change.key.startswith(LINKS) for change in state.written)
    loaded = await load_entries(state, SPACE)
    assert await stored_pointed_events(state, SPACE, loaded.values()) == {
        "event-000000",
        "event-000001",
    }
    hydrated = inline_history(await state.list(SPACE))
    restored = next(row for row in hydrated if row.key == "surface/entries/e1")
    assert restored.value["evidence"] == item.model_dump(mode="json")["evidence"]
    assert "evidence_count" not in restored.value
    assert not any(row.key.startswith((EVIDENCE, LINKS)) for row in hydrated)


@pytest.mark.anyio
@pytest.mark.parametrize("replicas", [1, 2])
async def test_rehandled_event_counts_only_newly_kept_replicas(replicas: int) -> None:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    await commit.apply(SPACE, proposal(historical(2), "seed"), trigger="seed")
    for attempt in range(3):
        loaded = await load_entries(state, SPACE)
        for _ in range(replicas):
            add_evidence(loaded, app_actor(event_id="replayed", when=NOW), "e1", "new")
        await commit.apply(SPACE, proposal(loaded["e1"], f"try-{attempt}"), trigger="replayed")
        kept = (await load_entries(state, SPACE))["e1"]
        assert kept.evidence_count == 2 + replicas
        assert len(await evidence_for(state, SPACE, kept)) == kept.evidence_count
    assert not any(change.key.startswith(EVIDENCE) for change in state.written)


@pytest.mark.anyio
async def test_count_ignores_proposed_counter_and_keeps_new_and_replayed_events() -> None:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    await commit.apply(SPACE, proposal(historical(2), "seed"), trigger="seed")
    # A full historical proposal overlaps two kept observations and adds one new event.
    item = historical(3).model_copy(update={"evidence_count": 900})
    await commit.apply(SPACE, proposal(item, "mixed"), trigger="mixed")
    loaded = (await load_entries(state, SPACE))["e1"]
    assert loaded.evidence_count == 3
    assert len(await evidence_for(state, SPACE, loaded)) == 3


def test_path_components_and_same_event_replicas_are_preserved() -> None:
    item = historical(1, entry_id="a/b")
    replica = item.evidence[0].model_dump(mode="json")
    raw = {**item.model_dump(mode="json"), "evidence": [replica, replica], "evidence_count": 2}
    split = externalise([Delta("surface/entries/a/b", raw)])
    cold = next(delta for delta in split if delta.key.startswith(EVIDENCE))
    assert cold.key == "surface/evidence/a%2Fb/event-000000"
    assert cold.value is not None
    assert len(cold.value["replicas"]) == 2


@pytest.mark.anyio
async def test_conflicting_evidence_cannot_overwrite_a_kept_observation() -> None:
    state = MeasuredState()
    commit = Committer(InMemoryEventLedger(), state, clock=lambda: NOW)
    item = historical(1)
    await commit.apply(SPACE, proposal(item, "seed"), trigger="seed")
    before = await state.list(SPACE)
    different = item.model_copy(
        update={"evidence": (item.evidence[0].model_copy(update={"summary": "rewritten history"}),)}
    )
    with pytest.raises(ValueError, match="evidence is immutable"):
        await commit.apply(SPACE, proposal(different, "rewrite"), trigger="rewrite")
    assert await state.list(SPACE) == before


@pytest.mark.anyio
async def test_migration_leaves_malformed_legacy_rows_for_diagnostics() -> None:
    from ppma.core.history import legacy_deltas

    state = MeasuredState()
    bad = StateChange("surface/entries/broken", {"evidence": "bad"})
    await state.commit(SPACE, [bad], CommitProvenance("test", "seed", None, (), NOW))
    assert await legacy_deltas(state, SPACE) == ()
    record = await state.get(SPACE, bad.key)
    assert record is not None
    assert record.value == bad.value
