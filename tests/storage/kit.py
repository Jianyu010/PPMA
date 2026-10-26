"""Backend-agnostic tests for the persistence write ports.

Each function below is an async scenario that receives factories producing fresh, isolated store
instances, so a future SQLite/Postgres adapter can re-run the identical suite. They describe the
port CONTRACT (``ppma.storage.ports.write``), so they live here rather than under
``tests/storage/adapters/``; a concrete test module (``tests/storage/adapters/test_memory.py``)
wires them to the in-memory
factories and drives them with ``asyncio.run``.
"""

import asyncio
import hashlib
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.storage.ports.read import CommitProvenance, LedgerEntry
from ppma.storage.ports.write import (
    BoundaryStore,
    ConflictError,
    EventLedger,
    FileStore,
    Index,
    StateChange,
    StateStore,
)
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.ids import new_ulid

LedgerFactory = Callable[[], EventLedger]
StateFactory = Callable[[], StateStore]
FileFactory = Callable[[], FileStore]
IndexFactory = Callable[[], Index]
# An authorized boundary is only meaningful over a ledger whose appends are ordered against the
# state writes, so this factory hands back the whole ordered triple, not three independent stores.
BoundaryFactory = Callable[[], "tuple[EventLedger, StateStore, BoundaryStore]"]

LedgerCheck = Callable[[LedgerFactory], Coroutine[Any, Any, None]]
StateCheck = Callable[[StateFactory], Coroutine[Any, Any, None]]
FileCheck = Callable[[FileFactory], Coroutine[Any, Any, None]]
IndexCheck = Callable[[IndexFactory], Coroutine[Any, Any, None]]
BoundaryCheck = Callable[[BoundaryFactory], Coroutine[Any, Any, None]]

FIXED_TIME = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _message(space: str, etype: str = "notes.page_saved") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=etype,
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=FIXED_TIME,
    )


def _provenance(trigger: str = "msg:test") -> CommitProvenance:
    return CommitProvenance(
        actor="epistemic.commit",
        trigger=trigger,
        decision_id=None,
        basis=(),
        at=FIXED_TIME,
    )


# ---------------------------------------------------------------- EventLedger


async def check_ledger_seq_starts_at_one_and_gapless(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    for _ in range(3):
        await ledger.append(space, _message(space))
    assert await ledger.head(space) == 3
    assert [entry.seq for entry in await ledger.read(space, after=0, limit=100)] == [1, 2, 3]


async def check_ledger_dedupe_returns_original(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    message = _message(space)
    first = await ledger.append(space, message)
    dup = await ledger.append(space, message)
    assert first.duplicate is False
    assert first.entry.seq == 1
    assert dup.duplicate is True
    assert dup.entry == first.entry
    assert await ledger.head(space) == 1


async def check_ledger_space_mismatch_raises(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    message = _message("other-space")
    with pytest.raises(ValueError, match="space"):
        await ledger.append("space1", message)


async def check_ledger_read_and_get(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    messages = [_message(space) for _ in range(5)]
    for message in messages:
        await ledger.append(space, message)
    assert [entry.seq for entry in await ledger.read(space, after=2, limit=2)] == [3, 4]
    assert list(await ledger.read(space, after=99, limit=10)) == []
    entry = await ledger.get(space, messages[1].id)
    assert entry is not None
    assert entry.seq == 2
    assert await ledger.get(space, new_ulid()) is None


async def check_ledger_read_returns_copies(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="notes.page_saved",
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=FIXED_TIME,
        payload={"nested": {"x": 1}},
    )
    await ledger.append(space, message)
    page = await ledger.read(space, after=0, limit=1)
    assert len(page) == 1
    assert page[0].message.payload["nested"]["x"] == 1
    page[0].message.payload["nested"]["x"] = 42
    read_back = await ledger.read(space, after=0, limit=1)
    assert read_back[0].message.payload["nested"]["x"] == 1


async def check_ledger_follow_catch_up_and_live(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    for _ in range(3):
        await ledger.append(space, _message(space))
    stream = ledger.follow(space, after=1)
    caught_up = [await asyncio.wait_for(anext(stream), timeout=2.0) for _ in range(2)]
    assert [entry.seq for entry in caught_up] == [2, 3]
    await ledger.append(space, _message(space))
    live = await asyncio.wait_for(anext(stream), timeout=2.0)
    assert live.seq == 4


async def check_ledger_follow_cancellation(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    stream = ledger.follow(space, after=0)

    async def pull() -> LedgerEntry:
        return await anext(stream)

    task: asyncio.Task[LedgerEntry] = asyncio.create_task(pull())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def check_ledger_concurrent_appends(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    messages = [_message(space) for _ in range(50)]
    results = await asyncio.gather(*(ledger.append(space, message) for message in messages))
    assert all(not result.duplicate for result in results)
    seqs = [result.entry.seq for result in results]
    assert sorted(seqs) == list(range(1, 51))
    assert len(set(seqs)) == 50
    assert await ledger.head(space) == 50
    assert [entry.seq for entry in await ledger.read(space, after=0, limit=100)] == list(
        range(1, 51)
    )


async def check_ledger_isolation(make_ledger: LedgerFactory) -> None:
    ledger = make_ledger()
    space = "space1"
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="notes.page_saved",
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=FIXED_TIME,
        payload={"nested": {"x": 1}},
        resources=[ResourceRef(uri="notes://page/1")],
    )
    await ledger.append(space, message)
    message.payload["nested"]["x"] = 99
    message.resources.append(ResourceRef(uri="notes://page/2"))

    entry = await ledger.get(space, message.id)
    assert entry is not None
    assert entry.message.payload["nested"]["x"] == 1
    assert [resource.uri for resource in entry.message.resources] == ["notes://page/1"]

    entry.message.payload["nested"]["x"] = 42
    entry.message.resources.append(ResourceRef(uri="notes://page/3"))

    read_back = await ledger.get(space, message.id)
    assert read_back is not None
    assert read_back.message.payload["nested"]["x"] == 1
    assert [resource.uri for resource in read_back.message.resources] == ["notes://page/1"]


# ---------------------------------------------------------------- StateStore


async def check_state_version_starts_at_zero_and_increments(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    assert await store.version(space) == 0
    first = await store.commit(space, [StateChange(key="a", value={"v": 1})], _provenance())
    assert first.version == 1
    second = await store.commit(space, [StateChange(key="b", value={"v": 2})], _provenance())
    assert second.version == 2
    assert await store.version(space) == 2


async def check_state_conflict_leaves_state_untouched(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    await store.commit(space, [StateChange(key="a", value={"v": 1})], _provenance())
    with pytest.raises(ConflictError) as exc:
        await store.commit(
            space,
            [StateChange(key="b", value={"v": 2})],
            _provenance(),
            expected_version=0,
        )
    assert exc.value.expected == 0
    assert exc.value.actual == 1
    assert await store.version(space) == 1
    assert await store.get(space, "b") is None
    assert await store.get(space, "a") is not None


async def check_state_delete_via_none(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    await store.commit(space, [StateChange(key="a", value={"v": 1})], _provenance())
    result = await store.commit(space, [StateChange(key="a", value=None)], _provenance())
    assert result.records == ()
    assert await store.get(space, "a") is None


async def check_state_empty_changes_raises(make_store: StateFactory) -> None:
    store = make_store()
    with pytest.raises(ValueError, match="at least one change"):
        await store.commit("space1", [], _provenance())


async def check_state_list_sorted_by_prefix(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    await store.commit(
        space,
        [
            StateChange(key="dispatches/j1", value={"n": 3}),
            StateChange(key="memory/about_me/s2", value={"n": 4}),
            StateChange(key="apps/calendar/manifest", value={"n": 1}),
            StateChange(key="memory/about_me/s1", value={"n": 2}),
        ],
        _provenance(),
    )
    all_keys = [record.key for record in await store.list(space, prefix="")]
    assert all_keys == [
        "apps/calendar/manifest",
        "dispatches/j1",
        "memory/about_me/s1",
        "memory/about_me/s2",
    ]
    memory_keys = [record.key for record in await store.list(space, prefix="memory/")]
    assert memory_keys == ["memory/about_me/s1", "memory/about_me/s2"]


async def check_state_records_returned_in_key_order(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    result = await store.commit(
        space,
        [
            StateChange(key="c", value={"v": 3}),
            StateChange(key="a", value={"v": 1}),
            StateChange(key="b", value={"v": 2}),
        ],
        _provenance(),
    )
    assert [record.key for record in result.records] == ["a", "b", "c"]


async def check_state_provenance_stored(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    provenance = _provenance(trigger="dispatch:j1")
    await store.commit(space, [StateChange(key="a", value={"v": 1})], provenance)
    record = await store.get(space, "a")
    assert record is not None
    assert record.provenance == provenance
    assert record.provenance.actor == "epistemic.commit"


async def check_state_isolation(make_store: StateFactory) -> None:
    store = make_store()
    space = "space1"
    value: dict[str, Any] = {"nested": {"x": 1}, "items": [1, 2]}
    await store.commit(space, [StateChange(key="a", value=value)], _provenance())
    value["nested"]["x"] = 99
    value["items"].append(3)

    record = await store.get(space, "a")
    assert record is not None
    assert record.value["nested"]["x"] == 1
    assert record.value["items"] == [1, 2]

    record.value["nested"]["x"] = 42
    record.value["items"].append(99)

    read_back = await store.get(space, "a")
    assert read_back is not None
    assert read_back.value["nested"]["x"] == 1
    assert read_back.value["items"] == [1, 2]

    listed = await store.list(space, prefix="")
    assert len(listed) == 1
    listed[0].value["nested"]["x"] = 7
    final = await store.get(space, "a")
    assert final is not None
    assert final.value["nested"]["x"] == 1


# ---------------------------------------------------------------- FileStore


async def check_file_content_addressing(make_files: FileFactory) -> None:
    store = make_files()
    space = "space1"
    first = await store.put(space, b"hello", mime_type="text/plain")
    second = await store.put(space, b"hello", mime_type="text/plain")
    other = await store.put(space, b"world", mime_type="text/plain")
    assert first.file_id == hashlib.sha256(b"hello").hexdigest()
    assert second == first
    assert other.file_id != first.file_id
    assert await store.read(space, first.file_id) == b"hello"


async def check_file_stat_unknown_and_read_keyerror(make_files: FileFactory) -> None:
    store = make_files()
    space = "space1"
    assert await store.stat(space, "does-not-exist") is None
    with pytest.raises(KeyError):
        await store.read(space, "does-not-exist")


# ---------------------------------------------------------------- Index


async def check_index_ranking_and_zero_exclusion(make_index: IndexFactory) -> None:
    index = make_index()
    space = "space1"
    await index.upsert(space, "k1", "gauss law and electric field")
    await index.upsert(space, "k2", "the law of thermodynamics")
    await index.upsert(space, "k3", "completely unrelated")
    hits = await index.search(space, "gauss law", k=10)
    assert [hit.key for hit in hits] == ["k1", "k2"]
    assert hits[0].score == 2.0
    assert hits[1].score == 1.0


async def check_index_ties_broken_by_key(make_index: IndexFactory) -> None:
    index = make_index()
    space = "space1"
    await index.upsert(space, "zzz", "gauss")
    await index.upsert(space, "aaa", "gauss")
    hits = await index.search(space, "gauss", k=10)
    assert [hit.key for hit in hits] == ["aaa", "zzz"]


async def check_index_snippet_is_first_120_chars(make_index: IndexFactory) -> None:
    index = make_index()
    space = "space1"
    long_text = "x" * 200
    await index.upsert(space, "k", long_text)
    hits = await index.search(space, "x", k=1)
    assert len(hits) == 1
    assert hits[0].snippet == long_text[:120]


async def check_index_delete_removes(make_index: IndexFactory) -> None:
    index = make_index()
    space = "space1"
    await index.upsert(space, "k", "gauss law")
    await index.delete(space, "k")
    assert list(await index.search(space, "gauss")) == []


# ------------------------------------------------------- BoundaryStore


def _boundary_change(boundary: int, key: str = "mission_keys/x") -> StateChange:
    return StateChange(key=key, value={"boundary": boundary})


async def check_boundary_pins_the_ledger_head(make_boundary: BoundaryFactory) -> None:
    """The boundary is the ledger's exact head, handed to ``build`` and returned (§12.3)."""
    ledger, state, boundary_store = make_boundary()
    space = "space1"
    for _ in range(3):
        await ledger.append(space, _message(space))

    seen: list[int] = []

    def build(boundary: int) -> Sequence[StateChange]:
        seen.append(boundary)
        return [_boundary_change(boundary)]

    result = await boundary_store.commit_with_boundary(space, build, _provenance())

    assert seen == [3]
    assert result.boundary == 3
    assert result.version == 1
    assert [record.key for record in result.records] == ["mission_keys/x"]
    record = await state.get(space, "mission_keys/x")
    assert record is not None
    assert record.value == {"boundary": 3}
    assert await state.version(space) == 1
    # Committing state never moves the ledger.
    assert await ledger.head(space) == 3


async def check_boundary_never_undercounts_a_finished_append(
    make_boundary: BoundaryFactory,
) -> None:
    """Appends and boundary commits stay consistent while they interleave (§12.3).

    Every append that finished before a commit was issued is already committed to the ledger, so
    that commit's boundary must include it; and a boundary can never name a sequence the ledger
    has not assigned yet. Boundaries also never move backwards between sequential commits.
    """
    ledger, state, boundary_store = make_boundary()
    space = "space1"
    finished = 0
    seqs: list[int] = []
    boundaries: list[int] = []

    async def append_one() -> None:
        nonlocal finished
        result = await ledger.append(space, _message(space))
        seqs.append(result.entry.seq)
        finished += 1

    async def commit_one(index: int) -> int:
        result = await boundary_store.commit_with_boundary(
            space,
            lambda boundary: [_boundary_change(boundary, key=f"mission_keys/{index}")],
            _provenance(),
        )
        return result.boundary

    for index in range(4):
        already = finished
        _appended, _appended_again, boundary = await asyncio.gather(
            append_one(), append_one(), commit_one(index)
        )
        assert already <= boundary <= 8
        stored = await state.get(space, f"mission_keys/{index}")
        assert stored is not None
        assert stored.value == {"boundary": boundary}
        boundaries.append(boundary)

    assert sorted(seqs) == list(range(1, 9))
    assert await ledger.head(space) == 8
    assert boundaries == sorted(boundaries)
    assert await state.version(space) == 4


async def check_boundary_conflict_leaves_everything_untouched(
    make_boundary: BoundaryFactory,
) -> None:
    """A stale CAS decision runs no ``build`` and writes neither state nor a boundary."""
    ledger, state, boundary_store = make_boundary()
    space = "space1"
    await ledger.append(space, _message(space))
    await state.commit(space, [StateChange(key="a", value={"v": 1})], _provenance())

    built: list[int] = []

    def build(boundary: int) -> Sequence[StateChange]:
        built.append(boundary)
        return [_boundary_change(boundary)]

    with pytest.raises(ConflictError) as exc:
        await boundary_store.commit_with_boundary(space, build, _provenance(), expected_version=0)

    assert exc.value.expected == 0
    assert exc.value.actual == 1
    assert built == []
    assert await state.version(space) == 1
    assert await state.get(space, "mission_keys/x") is None
    assert await ledger.head(space) == 1


async def check_boundary_requires_at_least_one_change(make_boundary: BoundaryFactory) -> None:
    """``build`` returning nothing is refused, exactly as an empty ``commit`` is."""
    ledger, state, boundary_store = make_boundary()
    space = "space1"
    await ledger.append(space, _message(space))
    with pytest.raises(ValueError, match="at least one change"):
        await boundary_store.commit_with_boundary(space, lambda boundary: (), _provenance())
    assert await state.version(space) == 0
    assert await ledger.head(space) == 1


async def check_boundary_records_come_back_in_key_order(make_boundary: BoundaryFactory) -> None:
    _ledger, state, boundary_store = make_boundary()
    space = "space1"
    result = await boundary_store.commit_with_boundary(
        space,
        lambda boundary: [
            StateChange(key="mission_keys/c", value={"boundary": boundary}),
            StateChange(key="mission_keys/a", value={"boundary": boundary}),
            StateChange(key="mission_keys/b", value={"boundary": boundary}),
        ],
        _provenance(),
    )
    assert [record.key for record in result.records] == [
        "mission_keys/a",
        "mission_keys/b",
        "mission_keys/c",
    ]
    assert await state.version(space) == 1


# Every scenario a concrete test module should run, grouped by port.
LEDGER_CHECKS: Sequence[LedgerCheck] = (
    check_ledger_seq_starts_at_one_and_gapless,
    check_ledger_dedupe_returns_original,
    check_ledger_space_mismatch_raises,
    check_ledger_read_and_get,
    check_ledger_read_returns_copies,
    check_ledger_follow_catch_up_and_live,
    check_ledger_follow_cancellation,
    check_ledger_concurrent_appends,
    check_ledger_isolation,
)

STATE_CHECKS: Sequence[StateCheck] = (
    check_state_version_starts_at_zero_and_increments,
    check_state_conflict_leaves_state_untouched,
    check_state_delete_via_none,
    check_state_empty_changes_raises,
    check_state_list_sorted_by_prefix,
    check_state_records_returned_in_key_order,
    check_state_provenance_stored,
    check_state_isolation,
)

FILE_CHECKS: Sequence[FileCheck] = (
    check_file_content_addressing,
    check_file_stat_unknown_and_read_keyerror,
)

INDEX_CHECKS: Sequence[IndexCheck] = (
    check_index_ranking_and_zero_exclusion,
    check_index_ties_broken_by_key,
    check_index_snippet_is_first_120_chars,
    check_index_delete_removes,
)

BOUNDARY_CHECKS: Sequence[BoundaryCheck] = (
    check_boundary_pins_the_ledger_head,
    check_boundary_never_undercounts_a_finished_append,
    check_boundary_conflict_leaves_everything_untouched,
    check_boundary_requires_at_least_one_change,
    check_boundary_records_come_back_in_key_order,
)
