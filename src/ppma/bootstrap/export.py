"""``ppma export``: write a space's export from a data directory (#462, ADR-0035).

Opens the data directory's SQLite file and file store directly and reads them through the
read ports, without taking the server's lock: SQLite serves the reads next to a running server
(WAL), so the export works whether PPMA runs or not. Nothing is written to the data directory.
The zip goes to a private temporary file beside the target and is renamed into place, so a
failed export leaves no half-written file.
"""

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.bootstrap.data_dir import DataDir, default_data_dir
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.views import Views
from ppma.runtime.observe.export import Exporter
from ppma.storage.adapters.files import DiskFileStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore


class NoDataDir(FileNotFoundError):
    """The data directory holds no PPMA database (nothing to export)."""


async def export_space(
    target: Path, *, space: str, data_dir: Path | None = None, overwrite: bool = False
) -> dict[str, Any]:
    """Write ``space``'s export from ``data_dir`` (default: the install's) to ``target``.

    Refuses an existing ``target`` unless ``overwrite``. Returns the export's manifest.
    """
    directory = DataDir((data_dir or default_data_dir()).expanduser())
    if not directory.store.is_file():
        raise NoDataDir(f"no PPMA data in {directory.path}")
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} exists; choose another path or pass --force")
    target.parent.mkdir(parents=True, exist_ok=True)
    ledger = SqliteEventLedger(directory.store)
    state = SqliteStateStore(directory.store)
    try:
        exporter = Exporter(
            state,
            ledger,
            DiskFileStore(directory.files),
            Views(state, PluginRegistry(state)),
            clock=_utcnow,
        )
        fd, name = tempfile.mkstemp(dir=target.parent, prefix=".ppma-export-", suffix=".zip")
        try:
            with os.fdopen(fd, "wb") as handle:
                manifest = await exporter.write(space, handle)
            os.chmod(name, 0o600)
            os.replace(name, target)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
    finally:
        await ledger.close()
        await state.close()
    return manifest


def _utcnow() -> datetime:
    return datetime.now(UTC)
