"""Every public contract model exported to ``contracts/generated/schemas/``.

Add a model here when it becomes part of the contract; ``make contracts`` exports it.
"""

from pydantic import BaseModel

from ppma_contracts.explain import BasisItem, Explanation
from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    ManifestReceipt,
    PolicyEntry,
    ResourceDecl,
    ToolDecl,
)
from ppma_contracts.memory import MemoryView, MemoryViewList, MemoryViewSummary, Statement

SCHEMA_MODELS: tuple[type[BaseModel], ...] = (
    # manifest.py — app manifest and execution policy (docs/contract.md §5, §6)
    EventTypeDecl,
    ToolDecl,
    ResourceDecl,
    AppManifest,
    ManifestReceipt,
    PolicyEntry,
    # memory.py — memory view snapshots (docs/contract.md §8)
    Statement,
    MemoryView,
    MemoryViewSummary,
    MemoryViewList,
    # explain.py — decision explanations (docs/contract.md §7, §8)
    BasisItem,
    Explanation,
)
