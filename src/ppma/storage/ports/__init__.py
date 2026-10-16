"""Storage ports — Protocols only; implementations in ``ppma.storage.adapters``.

EventLedger (append-only, sequenced per space), StateStore (authoritative current state),
FileStore (ingested content, accepted artifacts), Index (derived, rebuildable).
Read ports live in ``read``; write ports in ``write``.

This package re-exports ONLY the read side (``__all__``). Write ports are imported as
``from ppma.storage.ports.write import ...`` so the AGENTS.md invariant-3 boundary — only
``ppma.core.commit`` may touch them — cannot be bypassed via
``from ppma.storage.ports import ...``.
"""

from ppma.storage.ports.read import (
    CommitProvenance,
    EventLedgerReader,
    FileReader,
    FileRef,
    IndexHit,
    IndexReader,
    JsonObject,
    LedgerEntry,
    StateReader,
    StateRecord,
)

__all__ = [
    "CommitProvenance",
    "EventLedgerReader",
    "FileReader",
    "FileRef",
    "IndexHit",
    "IndexReader",
    "JsonObject",
    "LedgerEntry",
    "StateReader",
    "StateRecord",
]
