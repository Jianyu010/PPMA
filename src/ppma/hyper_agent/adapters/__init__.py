"""HyperAgent adapters — implementations of the capability ports for models and harnesses.

With ``ppma.storage.adapters``, the ONLY place vendor SDKs may be imported (AGENTS.md invariant
5). Each vendor adapter ships as an optional extra (e.g. ``ppma[anthropic]``). Every port has a
deterministic ``fake`` adapter, used by tests and by ``ppma serve --profile fake``; ``replay``
holds record/replay (cassettes, readable fixture packs).
"""
