"""The layered delta track in ``core.commit`` (ADR-0041 point 3, #912).

The Committer writes one change-stating record per commit that changes the external surface
while a Worker is live, in the same state commit; pruning drops what every live Worker is past.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, BasisRef, DecisionKind, Delta, StaleDecision
from ppma.core.history import ENTRIES
from ppma.core.surface.entry import Entries, Entry
from ppma.core.surface.primitives import retire, set_confidence
from ppma.core.workers import (
    TRACK_PREFIX,
    Partition,
    WorkerRecord,
    track_key,
    worker_delta,
)
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import CommitResult, EventLedger, StateChange, StateStore
from tests.core.surface.helpers import add, at, core_actor

NOW = datetime(2026, 10, 20, 8, 0, tzinfo=UTC)
SPACE = "me"
ISSUE = "code://github/Jianyu010/PPMA/issues/912"


def _stores(tmp_path: Path, sqlite: bool) -> tuple[EventLedger, StateStore]:
    if sqlite:
        from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore

        path = tmp_path / "track.sqlite"
        return SqliteEventLedger(path), SqliteStateStore(path)
    return InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore(clock=lambda: NOW)


def _decision(n: int, entries: list[Entry], version: int | None) -> ActivationDecision:
    return ActivationDecision(
        decision_id=f"01JDECISION{n:015d}",
        kind=DecisionKind.UPDATE_STATE,
        rationale="test",
        basis=(BasisRef("trigger", f"t{n}"),),
        deltas=tuple(
            Delta(key=f"{ENTRIES}{e.entry_id}", value=e.model_dump(mode="json")) for e in entries
        ),
        expected_version=version,
    )


async def _seed_worker(state: StateStore, watermark: int) -> None:
    record = WorkerRecord(
        key=ISSUE,
        partition=Partition(space=SPACE, engine="fake"),
        watermark=watermark,
        created_at=NOW,
        last_input_at=NOW,
    )
    delta = worker_delta(record)
    await state.commit(
        SPACE,
        (StateChange(delta.key, delta.value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _track(state: StateStore) -> dict[str, dict[str, object]]:
    return {r.key: dict(r.value) for r in await state.list(SPACE, prefix=TRACK_PREFIX)}


async def _apply(committer: Committer, state: StateStore, n: int, entries: list[Entry]) -> int:
    version = await state.version(SPACE)
    applied = await committer.apply(SPACE, _decision(n, entries, version), trigger=f"t{n}")
    return applied.version


@pytest.mark.parametrize("sqlite", [False, True])
def test_a_surface_change_writes_one_track_record_in_the_same_commit(
    tmp_path: Path, sqlite: bool
) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, sqlite)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="g1", category="goal", text="Ship by 21 Oct")
        first = await _apply(committer, state, 1, [entries["g1"]])
        track = await _track(state)
        assert list(track) == [track_key(first)]
        record = track[track_key(first)]
        assert record["sequence"] == first
        assert record["trigger"] == "t1"
        assert record["entries"] == ["g1"]
        expected = f"Committed change #{first}:\n- entry g1 (goal) is new"
        assert str(record["text"]).startswith(expected)

        set_confidence(entries, core_actor(when=at(1)), "g1", 0.95)
        await _apply(committer, state, 2, [entries["g1"]])
        assert list(await _track(state)) == [track_key(first)], "reinforcement is no delta"

    asyncio.run(scenario())


def test_nothing_is_written_with_the_switch_off_or_no_live_worker(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="g1")
        on = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _apply(on, state, 1, [entries["g1"]])
        assert await _track(state) == {}
        await _seed_worker(state, watermark=0)
        add(entries, core_actor(), entry_id="g2")
        await _apply(Committer(ledger, state, clock=lambda: NOW), state, 2, [entries["g2"]])
        assert await _track(state) == {}

    asyncio.run(scenario())


def test_an_entry_below_the_external_threshold_gives_no_delta(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="low", confidence=0.3)
        await _apply(committer, state, 1, [entries["low"]])
        assert await _track(state) == {}
        set_confidence(entries, core_actor(when=at(1)), "low", 0.9)
        crossed = await _apply(committer, state, 2, [entries["low"]])
        text = str((await _track(state))[track_key(crossed)]["text"])
        assert "entry low (fact) is new" in text

    asyncio.run(scenario())


def test_a_stale_commit_writes_no_track_and_its_retry_writes_one(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="g1")
        stale = await state.version(SPACE) - 1
        with pytest.raises(StaleDecision):
            await committer.apply(SPACE, _decision(1, [entries["g1"]], stale), trigger="t1")
        assert await _track(state) == {}
        version = await _apply(committer, state, 1, [entries["g1"]])
        assert list(await _track(state)) == [track_key(version)]

    asyncio.run(scenario())


def test_a_decision_without_a_version_is_committed_against_the_tracked_one(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="g1")
        applied = await committer.apply(SPACE, _decision(1, [entries["g1"]], None), trigger="t1")
        assert list(await _track(state)) == [track_key(applied.version)]

    asyncio.run(scenario())


def test_pruning_drops_what_every_live_worker_is_past(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="a")
        one = await _apply(committer, state, 1, [entries["a"]])
        add(entries, core_actor(), entry_id="b")
        two = await _apply(committer, state, 2, [entries["b"]])
        assert list(await _track(state)) == [track_key(one), track_key(two)]
        await _seed_worker(state, watermark=one)
        add(entries, core_actor(), entry_id="c")
        three = await _apply(committer, state, 3, [entries["c"]])
        assert list(await _track(state)) == [track_key(two), track_key(three)]

    asyncio.run(scenario())


def test_retiring_an_entry_that_was_never_on_the_surface_is_no_delta(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="low", confidence=0.3)
        await _apply(committer, state, 1, [entries["low"]])
        retire(entries, core_actor(when=at(1)), "low", "stale")
        await _apply(committer, state, 2, [entries["low"]])
        assert await _track(state) == {}
        add(entries, core_actor(), entry_id="hi", confidence=0.9)
        await _apply(committer, state, 3, [entries["hi"]])
        retire(entries, core_actor(when=at(2)), "hi", "done")
        gone = await _apply(committer, state, 4, [entries["hi"]])
        assert 'was retired: "done"' in str((await _track(state))[track_key(gone)]["text"])

    asyncio.run(scenario())


class _SpyStore(InMemoryStateStore):
    """An in-memory store that records the version each commit checks."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.expected: list[int | None] = []

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        self.expected.append(expected_version)
        return await super().commit(space, changes, provenance, expected_version=expected_version)


def test_a_prune_alone_does_not_pin_a_versionless_commit() -> None:
    async def scenario() -> None:
        state = _SpyStore()
        ledger = InMemoryEventLedger(clock=lambda: NOW)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="a")
        one = await _apply(committer, state, 1, [entries["a"]])
        await _seed_worker(state, watermark=one)
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000009",
            kind=DecisionKind.UPDATE_STATE,
            rationale="no entries",
            basis=(BasisRef("trigger", "t9"),),
            deltas=(Delta(key="settings/x", value={"v": 1}),),
            expected_version=None,
        )
        state.expected.clear()
        await committer.apply(SPACE, decision, trigger="t9")
        assert state.expected == [None]
        assert await _track(state) == {}, "the prune still ran"

    asyncio.run(scenario())


def test_an_entry_created_and_retired_in_one_commit_is_no_delta(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger, state = _stores(tmp_path, False)
        committer = Committer(ledger, state, clock=lambda: NOW, workers=True)
        await _seed_worker(state, watermark=0)
        entries: Entries = {}
        add(entries, core_actor(), entry_id="brief", confidence=0.9)
        retire(entries, core_actor(when=at(1)), "brief", "superseded")
        await _apply(committer, state, 1, [entries["brief"]])
        assert await _track(state) == {}

    asyncio.run(scenario())
