"""In-memory storage adapters for the ``ppma.storage.ports`` write ports.

Four single-loop, async-safe stores — ``InMemoryEventLedger``, ``InMemoryStateStore``,
``InMemoryFileStore`` and ``InMemoryIndex`` — each implementing the matching WRITE Protocol from
``ppma.storage.ports.write`` (ARCHITECTURE.md §2, 04 Persistence). They back the test suite and
the ``ppma serve --profile fake`` mock backend that app repositories develop against (AGENTS.md §8).

Thread-safety model: these are async-safe within ONE event loop, never across threads. Each space
gets its own ``asyncio.Lock`` (plus an ``asyncio.Condition`` for the ledger's ``follow``) guarding
every mutation; reads are lock-free because dict/list access between ``await`` points is atomic in a
single loop. Every timestamp comes from an injectable ``clock`` (default: ``datetime.now(UTC)``).
"""

import asyncio
import copy
import hashlib
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ppma.storage.ports.read import CommitProvenance, FileRef, IndexHit, LedgerEntry, StateRecord
from ppma.storage.ports.write import (
    AppendResult,
    BoundaryCommitResult,
    BoundaryUnavailable,
    CommitResult,
    ConflictError,
    StateChange,
)
from ppma_contracts.envelope import Message

if TYPE_CHECKING:
    from ppma.storage.ports.write import EventLedger, FileStore, Index, StateStore


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _copy_entry(entry: LedgerEntry) -> LedgerEntry:
    """Deep copy of a ledger entry so callers cannot reach the stored message."""
    return LedgerEntry(
        space=entry.space,
        seq=entry.seq,
        message=entry.message.model_copy(deep=True),
        recorded_at=entry.recorded_at,
    )


def _copy_record(record: StateRecord) -> StateRecord:
    """Deep copy of a state record so callers cannot reach the stored value."""
    return StateRecord(
        space=record.space,
        key=record.key,
        value=copy.deepcopy(record.value),
        version=record.version,
        updated_at=record.updated_at,
        provenance=record.provenance,
    )


class _LedgerSpace:
    """The per-space lock and condition guarding one ledger space."""

    __slots__ = ("condition", "lock")

    def __init__(self, lock: asyncio.Lock) -> None:
        self.lock = lock
        self.condition = asyncio.Condition(lock)


class _SpaceLocks:
    """Registry of per-space ``asyncio.Lock``s, created lazily on first use.

    Passing ONE registry to a ledger and a state store is what makes their per-space operations
    ordered against each other (``in_memory_storage``); the default is one registry per store.
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def for_space(self, space: str) -> asyncio.Lock:
        lock = self._locks.get(space)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[space] = lock
        return lock


class InMemoryEventLedger:
    """In-memory, append-only, per-space event ledger (``EventLedger``).

    ``append`` is idempotent on ``message.id`` within a space: a repeat returns the ORIGINAL entry
    with ``duplicate=True`` and does not grow the ledger. ``seq`` is ``len + 1`` at append time,
    so sequences are gapless and start at 1. ``follow`` replays stored entries after the cursor,
    then waits on a per-space condition notified by ``append``; it is cancelled by its consumer.
    """

    def __init__(
        self, *, clock: Callable[[], datetime] | None = None, order: _SpaceLocks | None = None
    ) -> None:
        self._clock = clock if clock is not None else _utcnow
        self._order = order if order is not None else _SpaceLocks()
        self._entries: dict[str, list[LedgerEntry]] = {}
        self._by_id: dict[str, dict[str, LedgerEntry]] = {}
        self._spaces: dict[str, _LedgerSpace] = {}

    def _space(self, name: str) -> _LedgerSpace:
        state = self._spaces.get(name)
        if state is None:
            state = _LedgerSpace(self._order.for_space(name))
            self._spaces[name] = state
        return state

    async def get(self, space: str, message_id: str) -> LedgerEntry | None:
        entry = self._by_id.get(space, {}).get(message_id)
        return _copy_entry(entry) if entry is not None else None

    async def read(self, space: str, *, after: int = 0, limit: int = 100) -> Sequence[LedgerEntry]:
        page = [entry for entry in self._entries.get(space, []) if entry.seq > after][:limit]
        return [_copy_entry(entry) for entry in page]

    async def head(self, space: str) -> int:
        entries = self._entries.get(space, [])
        return entries[-1].seq if entries else 0

    async def append(self, space: str, message: Message) -> AppendResult:
        if message.space != space:
            raise ValueError(
                f"message.space {message.space!r} does not match ledger space {space!r}"
            )
        state = self._space(space)
        async with state.lock:
            existing = self._by_id.get(space, {}).get(message.id)
            if existing is not None:
                return AppendResult(entry=_copy_entry(existing), duplicate=True)
            seq = len(self._entries.get(space, [])) + 1
            entry = LedgerEntry(
                space=space,
                seq=seq,
                message=message.model_copy(deep=True),
                recorded_at=self._clock(),
            )
            self._entries.setdefault(space, []).append(entry)
            self._by_id.setdefault(space, {})[message.id] = entry
            state.condition.notify_all()
            return AppendResult(entry=_copy_entry(entry), duplicate=False)

    def follow(self, space: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        state = self._space(space)

        async def stream() -> AsyncIterator[LedgerEntry]:
            cursor = after
            while True:
                batch: list[LedgerEntry] = []
                async with state.lock:
                    entries = self._entries.get(space, [])
                    pending = [entry for entry in entries if entry.seq > cursor]
                    if pending:
                        batch = list(pending)
                        cursor = batch[-1].seq
                    else:
                        await state.condition.wait()
                for entry in batch:
                    yield _copy_entry(entry)

        return stream()


class InMemoryStateStore:
    """In-memory authoritative current-state store (``StateStore``).

    ``commit`` is all-or-nothing: it checks for a version conflict and an empty change set BEFORE
    applying anything, so a failed commit leaves state untouched. Keys are slash-separated strings;
    the space version is 0 before the first commit and +1 per commit. Returned records are in key
    order.
    """

    def __init__(
        self, *, clock: Callable[[], datetime] | None = None, order: _SpaceLocks | None = None
    ) -> None:
        self._clock = clock if clock is not None else _utcnow
        self._records: dict[str, dict[str, StateRecord]] = {}
        self._versions: dict[str, int] = {}
        self._locks = order if order is not None else _SpaceLocks()

    async def get(self, space: str, key: str) -> StateRecord | None:
        record = self._records.get(space, {}).get(key)
        return _copy_record(record) if record is not None else None

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return [
            _copy_record(record)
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
        lock = self._locks.for_space(space)
        async with lock:
            return self._commit_locked(space, changes, provenance, expected_version)

    def _commit_locked(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        expected_version: int | None,
    ) -> CommitResult:
        """Apply ``changes``; the caller holds this space's ordering lock (see ``_SpaceLocks``)."""
        current = self._versions.get(space, 0)
        if expected_version is not None and expected_version != current:
            raise ConflictError(expected=expected_version, actual=current)
        if not changes:
            raise ValueError("commit requires at least one change")
        new_version = current + 1
        stamp = self._clock()
        records = dict(self._records.get(space, {}))
        written: dict[str, StateRecord] = {}
        for change in changes:
            if change.value is None:
                records.pop(change.key, None)
                written.pop(change.key, None)
            else:
                record = StateRecord(
                    space=space,
                    key=change.key,
                    value=copy.deepcopy(change.value),
                    version=new_version,
                    updated_at=stamp,
                    provenance=provenance,
                )
                records[change.key] = record
                written[change.key] = record
        self._records[space] = records
        self._versions[space] = new_version
        return CommitResult(
            version=new_version,
            records=tuple(
                sorted(
                    (_copy_record(record) for record in written.values()),
                    key=lambda record: record.key,
                )
            ),
        )


class InMemoryLedgerBoundary:
    """The authorized-boundary capability over one ORDERED in-memory ledger/state pair.

    Build the pair with :func:`in_memory_storage`, which gives both stores the same per-space
    ordering registry; a boundary over unshared stores is refused, because its "boundary" would
    not be ordered against ``append`` and could name a sequence a concurrent append then takes.
    """

    def __init__(self, ledger: InMemoryEventLedger, state: InMemoryStateStore) -> None:
        if ledger._order is not state._locks:
            raise BoundaryUnavailable(
                "an in-memory ledger boundary needs one ledger and state sharing their "
                "per-space ordering; build them with in_memory_storage()"
            )
        self._ledger = ledger
        self._state = state

    async def commit_with_boundary(
        self,
        space: str,
        build: Callable[[int], Sequence[StateChange]],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> BoundaryCommitResult:
        async with self._state._locks.for_space(space):
            # Refuse a stale decision before anything else, so it neither runs ``build`` nor
            # consumes a boundary (``_commit_locked`` re-checks under the same held lock).
            current = self._state._versions.get(space, 0)
            if expected_version is not None and expected_version != current:
                raise ConflictError(expected=expected_version, actual=current)
            # The ledger's ``append`` takes the SAME lock, so holding it makes this boundary
            # exact: every entry with seq <= boundary is already stored, and no append can
            # interleave before the changes below become visible.
            boundary = await self._ledger.head(space)
            changes = tuple(build(boundary))
            result = self._state._commit_locked(space, changes, provenance, expected_version)
        return BoundaryCommitResult(
            version=result.version, records=result.records, boundary=boundary
        )


def in_memory_storage(
    *, clock: Callable[[], datetime] | None = None
) -> tuple[InMemoryEventLedger, InMemoryStateStore, InMemoryLedgerBoundary]:
    """Build the in-memory ledger, state store and their authorized-boundary capability.

    The three share ONE per-space ordering registry, so an ``append``, a ``commit`` and a
    ``commit_with_boundary`` in a space are mutually ordered exactly as the SQLite adapters
    order them through one database file (handoff 2026-10-22 §12.3).
    """
    order = _SpaceLocks()
    ledger = InMemoryEventLedger(clock=clock, order=order)
    state = InMemoryStateStore(clock=clock, order=order)
    return ledger, state, InMemoryLedgerBoundary(ledger, state)


class InMemoryFileStore:
    """In-memory content-addressed file store (``FileStore``).

    ``file_id`` is the sha256 hex digest of the bytes; ``put`` of identical bytes in the same space
    returns the existing ``FileRef`` (content addressing). ``read`` raises ``KeyError`` for an
    unknown id.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utcnow
        self._refs: dict[str, dict[str, FileRef]] = {}
        self._data: dict[str, dict[str, bytes]] = {}
        self._locks = _SpaceLocks()

    async def stat(self, space: str, file_id: str) -> FileRef | None:
        return self._refs.get(space, {}).get(file_id)

    def resolve(self, uri: str) -> tuple[str, bytes] | None:
        """``(media type, bytes)`` of a ``files://sha256/<hex>`` URI held in any space."""
        prefix = "files://sha256/"
        digest = uri[len(prefix) :] if uri.startswith(prefix) else None
        # Called from a worker thread (the agents resolve attachments off the loop): read a
        # snapshot, never iterate the live maps while the loop may insert into them.
        for space, refs in list(self._refs.items()):
            ref = refs.get(digest) if digest is not None else None
            data = self._data.get(space, {}).get(digest) if digest is not None else None
            if ref is not None and data is not None:
                return ref.mime_type, data
        return None

    async def read(self, space: str, file_id: str) -> bytes:
        space_data = self._data.get(space, {})
        if file_id not in space_data:
            raise KeyError(f"no file {file_id!r} in space {space!r}")
        return space_data[file_id]

    async def put(
        self,
        space: str,
        data: bytes,
        *,
        mime_type: str,
        origin_uri: str | None = None,
    ) -> FileRef:
        digest = hashlib.sha256(data).hexdigest()
        lock = self._locks.for_space(space)
        async with lock:
            existing = self._refs.get(space, {}).get(digest)
            if existing is not None:
                return existing
            ref = FileRef(
                file_id=digest,
                space=space,
                mime_type=mime_type,
                size=len(data),
                sha256=digest,
                created_at=self._clock(),
                origin_uri=origin_uri,
            )
            self._refs.setdefault(space, {})[digest] = ref
            self._data.setdefault(space, {})[digest] = data
            return ref


class InMemoryIndex:
    """In-memory derived full-text index (``Index``); never a source of truth.

    ``search`` scores each indexed text by how many lower-cased query tokens it contains (0 →
    excluded), breaks ties by key ascending, and returns the first 120 chars as the snippet, best
    first.
    """

    def __init__(self) -> None:
        self._texts: dict[str, dict[str, str]] = {}
        self._locks = _SpaceLocks()

    async def search(self, space: str, query: str, *, k: int = 10) -> Sequence[IndexHit]:
        tokens = query.lower().split()
        scored: list[tuple[float, str, str]] = []
        for key, text in self._texts.get(space, {}).items():
            lowered = text.lower()
            score = sum(1 for token in tokens if token in lowered)
            if score > 0:
                scored.append((float(score), key, text))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            IndexHit(key=key, score=score, snippet=text[:120]) for score, key, text in scored[:k]
        ]

    async def upsert(self, space: str, key: str, text: str) -> None:
        lock = self._locks.for_space(space)
        async with lock:
            self._texts.setdefault(space, {})[key] = text

    async def delete(self, space: str, key: str) -> None:
        lock = self._locks.for_space(space)
        async with lock:
            self._texts.get(space, {}).pop(key, None)


if TYPE_CHECKING:
    _ledger: EventLedger = InMemoryEventLedger()
    _state: StateStore = InMemoryStateStore()
    _files: FileStore = InMemoryFileStore()
    _index: Index = InMemoryIndex()
