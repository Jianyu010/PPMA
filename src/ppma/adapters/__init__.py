"""Adapters — implementations of the south and storage ports.

The ONLY place vendor SDKs may be imported (AGENTS.md invariant 5). Each vendor adapter ships
as an optional extra (e.g. ``ppma[anthropic]``). Every port has a deterministic ``fake``
adapter, used by tests and by ``ppma serve --profile fake``.
"""
