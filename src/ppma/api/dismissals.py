"""The ``inbox`` app's dismissed notices and briefs: its own UI state, never memory (#647).

A notice or brief has one outcome, ``executed`` on receipt, so dismissing it cannot be a
``command.outcome``. The owner clearing it from the feed is the inbox's own state, like any app's
UI: no event, no Core commit, and PPMA learns nothing from it. The ids are kept in one small JSON
file under the data directory (``inbox/dismissed.json``), newest last and at most ``KEPT``; with
no data directory (``--profile fake``, tests) they are kept in memory only.

The automatic backup copies the SQLite store and ``files/`` only, so a restore brings dismissed
notices back; that is all it loses.
"""

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

KEPT = 2000
"""How many dismissed ids are kept: ten times the feed's ``FEED_LIMIT``, so an id is forgotten
only long after its item stopped being listed."""


class Dismissals:
    """The dismissed command ids, read once from ``path`` and written on every change."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._ids: dict[str, None] = dict.fromkeys(_read(path)) if path is not None else {}
        self._writing = asyncio.Lock()

    def __contains__(self, command_id: object) -> bool:
        return command_id in self._ids

    def __bool__(self) -> bool:
        return bool(self._ids)

    async def add(self, command_id: str) -> None:
        """Remember ``command_id`` as dismissed and persist the set before returning."""
        self._ids.pop(command_id, None)
        self._ids[command_id] = None
        for old in list(self._ids)[:-KEPT]:
            del self._ids[old]
        if self._path is None:
            return
        async with self._writing:
            await asyncio.to_thread(_write, self._path, list(self._ids))


def _read(path: Path) -> list[str]:
    """The ids saved at ``path``; none if it is missing or unreadable (logged, not raised)."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.warning("inbox: could not read the dismissed notices at %s", path, exc_info=True)
        return []
    ids = saved.get("dismissed") if isinstance(saved, dict) else None
    if not isinstance(ids, list):
        return []
    return [i for i in ids if isinstance(i, str)][-KEPT:]


def _write(path: Path, ids: list[str]) -> None:
    """Replace the file at ``path`` whole (a temporary file, then a rename), owner-only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with open(
            os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8"
        ) as file:
            json.dump({"dismissed": ids}, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
