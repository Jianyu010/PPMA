"""04 Persistence — storage PORTS (Protocols only; implementations in ``ppma.adapters.storage``).

EventLedger (append-only, sequenced per space), StateStore (authoritative current state),
FileStore (ingested content, accepted artifacts), Index (derived, rebuildable).
Read ports live in ``read``; write ports in ``write``.

This package re-exports ONLY the read side (``__all__``). Write ports are imported as
``from ppma.persistence.write import ...`` so the AGENTS.md invariant-3 boundary — only
``epistemic.commit`` may touch them — cannot be bypassed via ``from ppma.persistence import ...``.
"""

from ppma.persistence.read import (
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
