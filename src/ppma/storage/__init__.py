"""Storage — thin translation layer to storage backends (ARCHITECTURE.md §3).

``ports`` holds the Protocols (EventLedger, StateStore, FileStore, Index; read side in
``ports.read``, write side in ``ports.write``, importable only by ``ppma.core.commit``);
``adapters`` holds the implementations (in-memory, SQLite). Mechanical guarantees only:
it keeps and fetches, it never decides what is true or what to keep.
"""
