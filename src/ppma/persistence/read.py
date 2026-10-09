"""Read-side persistence ports (docs/architecture.md §2, 04 Persistence).

Query-only ``typing.Protocol``s plus the value types they exchange. Importable by any core
component. The ledger records the contract ``ppma_contracts.envelope.Message`` verbatim; a
``LedgerEntry.seq`` is the per-space stream cursor used as the SSE event id
(docs/contract.md §8). Write ports extend these readers and live in ``ppma.persistence.write``,
importable only by ``ppma.epistemic.commit`` (AGENTS.md invariant 3).
"""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ppma_contracts.envelope import Message

JsonObject = Mapping[str, Any]
"""A JSON-serializable state value. Opaque to the port; interpreted by the Epistemic Core."""


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One recorded message, sequenced per space.

    ``seq`` is the per-space sequence number — the stream cursor / SSE event id
    (docs/contract.md §8). It starts at 1, is gapless, and increases strictly in append order.
    """

    space: str
    seq: int
    message: Message
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class CommitProvenance:
    """Who committed a state change, on what basis (AGENTS.md invariant 9: always recorded).

    ``actor`` is the committing component (e.g. ``"epistemic.commit"``); ``trigger`` names what
    caused it (a message id, ``"timer:<id>"``, ``"dispatch:<id>"``); ``basis`` lists the references
    the change rests on (message ids, statement keys, resource uris).
    """

    actor: str
    trigger: str
    decision_id: str | None
    basis: tuple[str, ...]
    at: datetime


@dataclass(frozen=True, slots=True)
class StateRecord:
    """The current value of one state key, with the provenance of its last write.

    ``key`` is slash-separated, e.g. ``"apps/calendar/manifest"``,
    ``"memory/about_me/statements/<id>"``, ``"dispatches/<dispatch_id>"``. ``version`` is the
    space version at the commit that last wrote this key.
    """

    space: str
    key: str
    value: JsonObject
    version: int
    updated_at: datetime
    provenance: CommitProvenance


@dataclass(frozen=True, slots=True)
class FileRef:
    """Metadata for one stored file, returned by ``FileStore.put``."""

    file_id: str
    space: str
    mime_type: str
    size: int
    sha256: str
    created_at: datetime
    origin_uri: str | None


@dataclass(frozen=True, slots=True)
class IndexHit:
    """One search result from a derived index, best first."""

    key: str
    score: float
    snippet: str


class EventLedgerReader(Protocol):
    """Query side of the append-only, per-space event ledger."""

    async def get(self, space: str, message_id: str) -> LedgerEntry | None:
        """The entry for ``message_id`` in ``space``, or ``None`` if absent."""
        ...

    async def read(self, space: str, *, after: int = 0, limit: int = 100) -> Sequence[LedgerEntry]:
        """Entries with ``seq > after``, ascending, at most ``limit``."""
        ...

    async def head(self, space: str) -> int:
        """The highest ``seq`` in ``space`` (0 when empty)."""
        ...

    def follow(self, space: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        """Yields entries with ``seq > after`` in order, then keeps yielding new entries as they
        are appended. Never ends on its own — the consumer cancels. Backs the SSE stream
        (docs/contract.md §8).
        """
        ...


class StateReader(Protocol):
    """Query side of the authoritative current-state store."""

    async def get(self, space: str, key: str) -> StateRecord | None:
        """The current record for ``key``, or ``None`` if absent."""
        ...

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        """Records in ``space`` whose key starts with ``prefix``, sorted by key."""
        ...

    async def version(self, space: str) -> int:
        """The space version: 0 before the first commit, +1 per commit."""
        ...


class FileReader(Protocol):
    """Query side of the file store (PPMA-held copies of ingested/artifact content)."""

    async def stat(self, space: str, file_id: str) -> FileRef | None:
        """The ``FileRef`` for ``file_id``, or ``None`` if absent."""
        ...

    async def read(self, space: str, file_id: str) -> bytes:
        """The stored bytes; raises ``KeyError`` if ``file_id`` is absent."""
        ...


class IndexReader(Protocol):
    """Query side of the derived index.

    The index is derived and rebuildable; it is never a source of truth
    (docs/architecture.md §2, 04 Persistence).
    """

    async def search(self, space: str, query: str, *, k: int = 10) -> Sequence[IndexHit]:
        """Up to ``k`` hits in ``space`` for ``query``, best first."""
        ...
