"""Tests for the persistence-port Protocols and their value types (``ppma.storage.ports``).

Each Protocol gets a minimal dict-backed stub. Stubs are passed to functions annotated with the
Protocol so mypy checks structural conformance; scenarios run once with ``asyncio.run`` (no
pytest-asyncio).
"""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime

import pytest

from ppma.storage.ports.read import (
    CommitProvenance,
    EventLedgerReader,
    FileReader,
    FileRef,
    IndexHit,
    IndexReader,
    LedgerEntry,
    StateReader,
    StateRecord,
)
from ppma.storage.ports.write import (
    AppendResult,
    CommitResult,
    ConflictError,
    EventLedger,
    FileStore,
    Index,
    StateChange,
    StateStore,
)
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def _message(space: str, etype: str = "notes.page_saved") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=etype,
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=datetime(2026, 10, 9, tzinfo=UTC),
    )


def _provenance(trigger: str = "msg:test") -> CommitProvenance:
    return CommitProvenance(
        actor="epistemic.commit",
        trigger=trigger,
        decision_id=None,
        basis=(),
        at=datetime(2026, 10, 9, tzinfo=UTC),
    )


class FakeLedger:
    def __init__(self) -> None:
        self._entries: dict[str, list[LedgerEntry]] = {}
        self._by_id: dict[str, dict[str, LedgerEntry]] = {}

    def _sequence(self, space: str) -> list[LedgerEntry]:
        return self._entries.setdefault(space, [])

    async def get(self, space: str, message_id: str) -> LedgerEntry | None:
        return self._by_id.get(space, {}).get(message_id)

    async def read(self, space: str, *, after: int = 0, limit: int = 100) -> Sequence[LedgerEntry]:
        return [e for e in self._sequence(space) if e.seq > after][:limit]

    async def head(self, space: str) -> int:
        entries = self._sequence(space)
        return entries[-1].seq if entries else 0

    def follow(self, space: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        async def stream() -> AsyncIterator[LedgerEntry]:
            for entry in self._sequence(space):
                if entry.seq > after:
                    yield entry

        return stream()

    async def append(self, space: str, message: Message) -> AppendResult:
        if message.space != space:
            raise ValueError("message.space does not match the ledger space")
        existing = self._by_id.setdefault(space, {}).get(message.id)
        if existing is not None:
            return AppendResult(entry=existing, duplicate=True)
        seq = len(self._sequence(space)) + 1
        entry = LedgerEntry(
            space=space,
            seq=seq,
            message=message,
            recorded_at=datetime.now(UTC),
        )
        self._sequence(space).append(entry)
        self._by_id[space][message.id] = entry
        return AppendResult(entry=entry, duplicate=False)


class FakeStateStore:
    def __init__(self) -> None:
        self._records: dict[str, dict[str, StateRecord]] = {}
        self._versions: dict[str, int] = {}

    async def get(self, space: str, key: str) -> StateRecord | None:
        return self._records.get(space, {}).get(key)

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return [
            record
            for key, record in sorted(self._records.get(space, {}).items())
            if key.startswith(prefix)
        ]

    async def version(self, space: str) -> int:
        return self._versions.get(space, 0)

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        current = await self.version(space)
        if expected_version is not None and expected_version != current:
            raise ConflictError(expected=expected_version, actual=current)
        if not changes:
            raise ValueError("commit requires at least one change")
        new_version = current + 1
        written: list[StateRecord] = []
        space_records = self._records.setdefault(space, {})
        for change in changes:
            if change.value is None:
                space_records.pop(change.key, None)
            else:
                record = StateRecord(
                    space=space,
                    key=change.key,
                    value=change.value,
                    version=new_version,
                    updated_at=datetime.now(UTC),
                    provenance=provenance,
                )
                space_records[change.key] = record
                written.append(record)
        self._versions[space] = new_version
        return CommitResult(version=new_version, records=tuple(written))


class FakeFileStore:
    def __init__(self) -> None:
        self._files: dict[str, dict[str, FileRef]] = {}
        self._data: dict[str, dict[str, bytes]] = {}
        self._by_hash: dict[str, dict[str, str]] = {}

    async def stat(self, space: str, file_id: str) -> FileRef | None:
        return self._files.get(space, {}).get(file_id)

    async def read(self, space: str, file_id: str) -> bytes:
        try:
            return self._data[space][file_id]
        except KeyError:
            raise KeyError(f"no such file in space {space!r}: {file_id!r}") from None

    async def put(
        self,
        space: str,
        data: bytes,
        *,
        mime_type: str,
        origin_uri: str | None = None,
    ) -> FileRef:
        digest = hashlib.sha256(data).hexdigest()
        existing_id = self._by_hash.setdefault(space, {}).get(digest)
        if existing_id is not None:
            return self._files[space][existing_id]
        file_id = f"file:{digest}"
        ref = FileRef(
            file_id=file_id,
            space=space,
            mime_type=mime_type,
            size=len(data),
            sha256=digest,
            created_at=datetime.now(UTC),
            origin_uri=origin_uri,
        )
        self._files.setdefault(space, {})[file_id] = ref
        self._data.setdefault(space, {})[file_id] = data
        self._by_hash.setdefault(space, {})[digest] = file_id
        return ref


class FakeIndex:
    def __init__(self) -> None:
        self._texts: dict[str, dict[str, str]] = {}

    async def search(self, space: str, query: str, *, k: int = 10) -> Sequence[IndexHit]:
        hits = [
            IndexHit(key=key, score=1.0, snippet=text)
            for key, text in self._texts.get(space, {}).items()
            if query in text
        ]
        return sorted(hits, key=lambda hit: hit.score, reverse=True)[:k]

    async def upsert(self, space: str, key: str, text: str) -> None:
        self._texts.setdefault(space, {})[key] = text

    async def delete(self, space: str, key: str) -> None:
        self._texts.get(space, {}).pop(key, None)


# Protocol-annotated accessors: mypy checks each fake against the port it claims to implement.


async def use_event_ledger_append(
    ledger: EventLedger, space: str, message: Message
) -> AppendResult:
    return await ledger.append(space, message)


async def use_event_ledger_get(
    reader: EventLedgerReader, space: str, message_id: str
) -> LedgerEntry | None:
    return await reader.get(space, message_id)


async def use_event_ledger_read(
    reader: EventLedgerReader, space: str, *, after: int, limit: int
) -> Sequence[LedgerEntry]:
    return await reader.read(space, after=after, limit=limit)


async def use_event_ledger_head(reader: EventLedgerReader, space: str) -> int:
    return await reader.head(space)


async def use_event_ledger_follow(
    reader: EventLedgerReader, space: str, after: int
) -> list[LedgerEntry]:
    collected: list[LedgerEntry] = []
    async for entry in reader.follow(space, after=after):
        collected.append(entry)
        if len(collected) >= 100:
            break
    return collected


async def use_state_commit(
    store: StateStore,
    space: str,
    changes: Sequence[StateChange],
    provenance: CommitProvenance,
    *,
    expected_version: int | None = None,
) -> CommitResult:
    return await store.commit(space, changes, provenance, expected_version=expected_version)


async def use_state_get(reader: StateReader, space: str, key: str) -> StateRecord | None:
    return await reader.get(space, key)


async def use_state_list(reader: StateReader, space: str, prefix: str) -> Sequence[StateRecord]:
    return await reader.list(space, prefix=prefix)


async def use_state_version(reader: StateReader, space: str) -> int:
    return await reader.version(space)


async def use_file_put(store: FileStore, space: str, data: bytes, mime_type: str) -> FileRef:
    return await store.put(space, data, mime_type=mime_type)


async def use_file_stat(reader: FileReader, space: str, file_id: str) -> FileRef | None:
    return await reader.stat(space, file_id)


async def use_file_read(reader: FileReader, space: str, file_id: str) -> bytes:
    return await reader.read(space, file_id)


async def use_index_upsert(index: Index, space: str, key: str, text: str) -> None:
    await index.upsert(space, key, text)


async def use_index_delete(index: Index, space: str, key: str) -> None:
    await index.delete(space, key)


async def use_index_search(reader: IndexReader, space: str, query: str) -> Sequence[IndexHit]:
    return await reader.search(space, query)


def test_event_ledger_append_is_idempotent_and_reads_back() -> None:
    space = "space1"
    message = _message(space)

    async def scenario() -> tuple[int, int, bool]:
        ledger = FakeLedger()
        first = await use_event_ledger_append(ledger, space, message)
        dup = await use_event_ledger_append(ledger, space, message)
        head = await use_event_ledger_head(ledger, space)
        entries = await use_event_ledger_read(ledger, space, after=0, limit=10)
        assert first.duplicate is False
        assert first.entry.seq == 1
        return head, len(entries), dup.duplicate

    head, count, duplicate = asyncio.run(scenario())
    assert head == 1
    assert count == 1
    assert duplicate is True


def test_event_ledger_get_returns_none_when_absent() -> None:
    async def scenario() -> LedgerEntry | None:
        return await use_event_ledger_get(FakeLedger(), "space1", "01M4EATPWC50FRKYJKTQAP4XHW")

    assert asyncio.run(scenario()) is None


def test_event_ledger_append_rejects_mismatched_space() -> None:
    message = _message("other")

    async def scenario() -> None:
        with pytest.raises(ValueError, match="space"):
            await use_event_ledger_append(FakeLedger(), "space1", message)

    asyncio.run(scenario())


def test_event_ledger_follow_yields_entries_after_cursor() -> None:
    space = "space1"

    async def scenario() -> list[int]:
        ledger = FakeLedger()
        for _ in range(3):
            await use_event_ledger_append(ledger, space, _message(space))
        entries = await use_event_ledger_follow(ledger, space, after=1)
        return [entry.seq for entry in entries]

    assert asyncio.run(scenario()) == [2, 3]


def test_state_store_commit_writes_and_increments_version() -> None:
    space = "space1"

    async def scenario() -> tuple[int, StateRecord | None, Sequence[StateRecord]]:
        store = FakeStateStore()
        change = StateChange(key="apps/calendar/manifest", value={"name": "calendar"})
        result = await use_state_commit(store, space, [change], _provenance())
        record = await use_state_get(store, space, "apps/calendar/manifest")
        listed = await use_state_list(store, space, "apps/")
        return result.version, record, listed

    version, record, listed = asyncio.run(scenario())
    assert version == 1
    assert record is not None
    assert record.key == "apps/calendar/manifest"
    assert record.version == 1
    assert record.provenance.actor == "epistemic.commit"
    assert [r.key for r in listed] == ["apps/calendar/manifest"]


def test_state_store_version_starts_at_zero() -> None:
    async def scenario() -> int:
        return await use_state_version(FakeStateStore(), "space1")

    assert asyncio.run(scenario()) == 0


def test_state_store_commit_deletes_key_and_excludes_from_records() -> None:
    space = "space1"

    async def scenario() -> tuple[list[str], StateRecord | None]:
        store = FakeStateStore()
        await use_state_commit(store, space, [StateChange(key="a", value={"v": 1})], _provenance())
        result = await use_state_commit(
            store, space, [StateChange(key="a", value=None)], _provenance()
        )
        record = await use_state_get(store, space, "a")
        return [r.key for r in result.records], record

    records, record = asyncio.run(scenario())
    assert records == []
    assert record is None


def test_state_store_commit_rejects_empty_changes() -> None:
    async def scenario() -> None:
        with pytest.raises(ValueError, match="at least one change"):
            await use_state_commit(FakeStateStore(), "space1", [], _provenance())

    asyncio.run(scenario())


def test_state_store_commit_conflict_carries_expected_and_actual() -> None:
    space = "space1"

    async def scenario() -> None:
        store = FakeStateStore()
        await use_state_commit(store, space, [StateChange(key="a", value={"v": 1})], _provenance())
        with pytest.raises(ConflictError) as exc:
            await use_state_commit(
                store,
                space,
                [StateChange(key="b", value={"v": 2})],
                _provenance(),
                expected_version=0,
            )
        assert exc.value.expected == 0
        assert exc.value.actual == 1

    asyncio.run(scenario())


def test_state_store_commit_matches_expected_version() -> None:
    space = "space1"

    async def scenario() -> int:
        store = FakeStateStore()
        await use_state_commit(store, space, [StateChange(key="a", value={"v": 1})], _provenance())
        result = await use_state_commit(
            store,
            space,
            [StateChange(key="b", value={"v": 2})],
            _provenance(),
            expected_version=1,
        )
        return result.version

    assert asyncio.run(scenario()) == 2


def test_file_store_put_is_content_addressed() -> None:
    space = "space1"

    async def scenario() -> tuple[str, str]:
        store = FakeFileStore()
        first = await use_file_put(store, space, b"hello", "text/plain")
        await use_file_put(store, space, b"hello", "text/plain")
        different = await use_file_put(store, space, b"bye", "text/plain")
        return first.file_id, different.file_id

    first_id, different_id = asyncio.run(scenario())
    assert first_id == f"file:{hashlib.sha256(b'hello').hexdigest()}"
    assert different_id != first_id


def test_file_store_stat_and_read_roundtrip() -> None:
    space = "space1"

    async def scenario() -> tuple[FileRef | None, bytes]:
        store = FakeFileStore()
        ref = await use_file_put(store, space, b"hello", "text/plain")
        stat = await use_file_stat(store, space, ref.file_id)
        data = await use_file_read(store, space, ref.file_id)
        return stat, data

    stat, data = asyncio.run(scenario())
    assert stat is not None
    assert stat.size == len(b"hello")
    assert data == b"hello"


def test_file_store_read_missing_raises_keyerror() -> None:
    async def scenario() -> None:
        with pytest.raises(KeyError):
            await use_file_read(FakeFileStore(), "space1", "file:nope")

    asyncio.run(scenario())


def test_index_upsert_search_delete() -> None:
    space = "space1"

    async def scenario() -> tuple[Sequence[IndexHit], Sequence[IndexHit]]:
        index = FakeIndex()
        await use_index_upsert(index, space, "notes/page/1", "gauss law electric field")
        before = await use_index_search(index, space, "gauss")
        await use_index_delete(index, space, "notes/page/1")
        after = await use_index_search(index, space, "gauss")
        return before, after

    before, after = asyncio.run(scenario())
    assert [hit.key for hit in before] == ["notes/page/1"]
    assert list(after) == []
