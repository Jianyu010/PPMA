"""Core-owned mission records, scope checks and pure change construction.

This package holds no storage and no model calls: every module here reads typed values and
returns typed decisions or proposed record changes. Only :mod:`ppma.core.commit` applies them
through the storage write ports (AGENTS.md invariant 3, handoff doc §12).
"""
