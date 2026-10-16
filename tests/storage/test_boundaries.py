"""Guards the persistence read/write split at the package surface (AGENTS.md invariant 3).

``ppma.storage.ports`` re-exports only the read side, so ``from ppma.storage.ports import
EventLedger`` cannot bypass the write-port boundary; write ports are reached via ``from
ppma.storage.ports.write import ...``.
"""

from types import ModuleType

import ppma.storage.ports
import ppma.storage.ports.write as write


def _defined_public_names(module: ModuleType) -> set[str]:
    return {
        name
        for name, value in vars(module).items()
        if not name.startswith("_") and getattr(value, "__module__", None) == module.__name__
    }


def test_package_exports_no_write_port_names() -> None:
    write_defined = _defined_public_names(write)
    assert write_defined, "ppma.storage.ports.write should define public names"
    leaked = set(ppma.storage.ports.__all__) & write_defined
    assert not leaked, f"write-side names leaked through __all__: {sorted(leaked)}"


def test_package_exports_only_read_side() -> None:
    expected = {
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
    }
    assert set(ppma.storage.ports.__all__) == expected
