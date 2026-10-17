"""``ppma export``: write a space's export from a data directory (#462, ADR-0035).

Opens the data directory's SQLite file and file store directly and reads them through the
read ports, without taking the server's lock: SQLite serves the reads next to a running server
(WAL), so the export works whether PPMA runs or not. Nothing is written to the data directory.
The zip goes to a private temporary file beside the target and is renamed into place, so a
failed export leaves no half-written file.
"""

import contextlib
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.bootstrap.data_dir import DataDir, default_data_dir
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.views import Views
from ppma.runtime.observe.export import Exporter
from ppma.storage.adapters.files import DiskFileStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore

logger = logging.getLogger(__name__)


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
    if target.is_dir():
        raise IsADirectoryError(f"{target} is a directory; name the zip file to write")
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} exists; choose another path or pass --force")
    target.parent.mkdir(parents=True, exist_ok=True)
    async with contextlib.AsyncExitStack() as stores:
        # Each store is closed even when opening the next one fails.
        ledger = SqliteEventLedger(directory.store)
        stores.push_async_callback(_close, ledger.close)
        state = SqliteStateStore(directory.store)
        stores.push_async_callback(_close, state.close)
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
    return manifest


async def _close(close: Callable[[], Awaitable[None]]) -> None:
    """Close a store; a failure is logged, never the export's result (the zip may be written)."""
    try:
        await close()
    except Exception:
        logger.warning("closing an export store failed", exc_info=True)


def _utcnow() -> datetime:
    return datetime.now(UTC)
