"""04 Persistence — storage PORTS (Protocols only; implementations in ``ppma.adapters.storage``).

EventLedger (append-only, sequenced per space), StateStore (authoritative current state),
FileStore (ingested content, accepted artifacts), Index (derived, rebuildable).
Read ports live in ``read``; write ports in ``write``.
"""
