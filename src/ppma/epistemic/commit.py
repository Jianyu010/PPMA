"""Commit & projection — the ONLY code path that writes authoritative state.

Atomically commits accepted deltas with provenance, updates memory views, and emits
``ppma.memory_updated``. The only core module allowed to import ``ppma.persistence.write``
(AGENTS.md invariant 3, enforced by import-linter).
"""
