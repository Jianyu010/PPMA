"""Write-side persistence ports (docs/architecture.md §2, 04 Persistence).

Importable ONLY by ``ppma.epistemic.commit`` and the storage adapters implementing them
(AGENTS.md invariant 3, enforced by import-linter). Note that even ingress recording — the
Runtime doorbell appending an inbound event — goes through ``epistemic.commit``; the Runtime
never holds a write port.

Every write Protocol EXTENDS its read Protocol (``ppma.persistence.read``), so a storage adapter
implements one type per store. Value types that readers need (``LedgerEntry``, ``StateRecord``,
``CommitProvenance``, ``FileRef``, ``IndexHit``) live in ``read``.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from ppma.persistence.read import (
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
