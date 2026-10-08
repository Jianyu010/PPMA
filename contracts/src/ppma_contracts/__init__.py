"""PPMA north contract (v0) — the app ⇄ PPMA API. See docs/contract.md.

Runtime dependency: Pydantic only. Must never import ``ppma`` (AGENTS.md invariant 7).
"""

from importlib.metadata import version

__version__ = version("ppma-contracts")
