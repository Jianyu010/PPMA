"""Write-side persistence ports (ARCHITECTURE.md §2, 04 Persistence).

Importable ONLY by ``ppma.core.commit`` and the storage adapters implementing them
(AGENTS.md invariant 3, enforced by import-linter). Note that even ingress recording — the
Runtime doorbell appending an inbound event — goes through ``epistemic.commit``; the Runtime
never holds a write port.

Every write Protocol EXTENDS its read Protocol (``ppma.storage.ports.read``), so a storage adapter
implements one type per store. Value types that readers need (``LedgerEntry``, ``StateRecord``,
``CommitProvenance``, ``FileRef``, ``IndexHit``) live in ``read``.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from ppma.storage.ports.read import (
    CommitProvenance,
    EventLedgerReader,
    FileReader,
    FileRef,
    IndexReader,
    JsonObject,
    LedgerEntry,
    StateReader,
    StateRecord,
)
from ppma_contracts.envelope import Message


class ConflictError(Exception):
    """Optimistic-concurrency failure: the store version differs from the caller's expectation.

    ``expected`` is the version the caller assumed; ``actual`` is the store's current version.
    """

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"version conflict: expected {expected}, actual {actual}")


class BoundaryUnavailable(RuntimeError):
    """The adapter cannot fix a ledger boundary: this deployment has no ordered ledger/state pair.

    Raised by an implementation that needs one database (or one ordering point) shared with the
    event ledger and cannot see it; never raised on the state path itself.
    """


@dataclass(frozen=True, slots=True)
class AppendResult:
    """Outcome of one ``append``. ``duplicate`` is True when the message was already present."""

    entry: LedgerEntry
    duplicate: bool


@dataclass(frozen=True, slots=True)
class StateChange:
    """One requested state change. ``value`` of ``None`` deletes the key."""

    key: str
    value: JsonObject | None


@dataclass(frozen=True, slots=True)
class CommitResult:
    """Outcome of one atomic ``commit``.

    ``version`` is the new space version; ``records`` are the written records (deletes excluded).
    """

    version: int
    records: tuple[StateRecord, ...]


class EventLedger(EventLedgerReader, Protocol):
    """Append side of the ledger.

    Implementer contract: ``append`` is idempotent on ``message.id`` within a space — a repeat
    returns the ORIGINAL entry with ``duplicate=True`` and does not append. ``seq`` assignment is
    atomic. Raises ``ValueError`` if ``message.space != space``.
    """

    async def append(self, space: str, message: Message) -> AppendResult: ...


class StateStore(StateReader, Protocol):
    """Atomic write side of the state store.

    ``commit`` is all-or-nothing: raises ``ConflictError`` when ``expected_version`` is given and
    differs from the current version; raises ``ValueError`` on an empty ``changes``.
    """

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult: ...


@dataclass(frozen=True, slots=True)
class BoundaryCommitResult:
    """Outcome of one ``commit_with_boundary``.

    ``version`` and ``records`` are the state commit's own result; ``boundary`` is the ledger
    sequence the commit is ordered against — every ledger entry with ``seq <= boundary`` was
    durable before this state became visible, and no entry with ``seq > boundary`` was.
    """

    version: int
    records: tuple[StateRecord, ...]
    boundary: int


class BoundaryStore(Protocol):
    """The narrow authorized-boundary capability (handoff 2026-10-22 §12.3).

    ``commit_with_boundary`` publishes state and fixes the ledger boundary in ONE all-or-nothing
    step: it calls ``build(boundary)`` while the ordering point is held and commits exactly those
    changes. A caller that must reason about "the authorization in effect" — an approved route's
    ``start_sequence`` — may use ONLY this boundary. A sequence read through
    ``EventLedgerReader.head`` in a separate step is ordered against nothing and must never be
    stored as one.

    Ordering contract, identical for every adapter: a concurrent ``EventLedger.append`` in the
    same space lands either entirely before (its ``seq <= boundary``) or entirely after (its
    ``seq > boundary``) the published state. ``build`` must be synchronous and must not touch a
    store: it runs while the ordering point is held. Raises ``ConflictError`` on an
    ``expected_version`` mismatch, ``ValueError`` when ``build`` returns no changes, and
    ``BoundaryUnavailable`` when the deployment has no ordered ledger/state pair.
    """

    async def commit_with_boundary(
        self,
        space: str,
        build: Callable[[int], Sequence[StateChange]],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> BoundaryCommitResult: ...


class FileStore(FileReader, Protocol):
    """Write side of the file store.

    ``put`` is content-addressed: identical bytes in the same space return the existing
    ``FileRef``.
    """

    async def put(
        self,
        space: str,
        data: bytes,
        *,
        mime_type: str,
        origin_uri: str | None = None,
    ) -> FileRef: ...


class Index(IndexReader, Protocol):
    """Write side of the derived index. The index is never a source of truth."""

    async def upsert(self, space: str, key: str, text: str) -> None: ...

    async def delete(self, space: str, key: str) -> None: ...
