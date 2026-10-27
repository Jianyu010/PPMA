"""Durable shadow-run records: one row per sampled question (#160).

Storage's own vocabulary only — a row is a question id, a task, a time and the two answers as
JSON — so this adapter knows nothing about HyperAgent's ports (``bootstrap.shadow`` is the bridge
that turns a ``ShadowRecord`` into a row and back).

A record is written once, when its shadow answer (or its failure) is known, and an outcome is
attached afterwards by the same id or by the correlation the Core named the question with.
``put`` replaces a row with the same id: the id is derived from the question's content, so
re-running a take rewrites its questions rather than piling up near-duplicates next to them.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma.storage.adapters._sqlite_common import SqliteStoreBase, utc

_SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_records (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    at TEXT NOT NULL,
    s1 TEXT NOT NULL,
    s2 TEXT NOT NULL,
    outcome TEXT,
    correlation TEXT
);
CREATE INDEX IF NOT EXISTS shadow_records_at ON shadow_records(at);
CREATE INDEX IF NOT EXISTS shadow_records_correlation ON shadow_records(correlation)
"""


@dataclass(frozen=True, slots=True)
class ShadowRow:
    """One stored question: the two answers and the outcome, each already JSON-ready."""

    id: str
    task: str
    at: datetime
    s1: dict[str, Any]
    s2: dict[str, Any]
    outcome: dict[str, Any] | None = None
    correlation: str | None = None


def _dump(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


class SqliteShadowLog(SqliteStoreBase):
    """``ShadowRow`` records in the shared PPMA SQLite file (or an in-memory one)."""

    _SCHEMA_SQL = _SCHEMA

    async def put(self, row: ShadowRow) -> None:
        """Store ``row``, replacing a row with the same id."""
        await self._run(self._sync_put, row)

    async def attach_outcome(self, record_id: str, outcome: dict[str, Any]) -> bool:
        """Join ``outcome`` to ``record_id``; ``False`` when no such record exists."""
        return await self._run(self._sync_attach, record_id, outcome)

    async def attach_outcomes(self, correlation: str, outcome: dict[str, Any]) -> int:
        """Join ``outcome`` to every record of the decision ``correlation`` names."""
        return await self._run(self._sync_attach_correlated, correlation, outcome)

    async def recent(self, limit: int = 20) -> tuple[ShadowRow, ...]:
        """The newest rows, newest first."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        return await self._run(self._sync_recent, limit)

    def _sync_put(self, conn: sqlite3.Connection, row: ShadowRow) -> None:
        conn.execute(
            "INSERT INTO shadow_records (id, task, at, s1, s2, outcome, correlation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET task = excluded.task, at = excluded.at, "
            "s1 = excluded.s1, s2 = excluded.s2, "
            "outcome = COALESCE(excluded.outcome, shadow_records.outcome), "
            # A re-run of the same question from an unnamed decision keeps the name it had.
            "correlation = COALESCE(excluded.correlation, shadow_records.correlation)",
            (
                row.id,
                row.task,
                utc(row.at).isoformat(),
                _dump(row.s1),
                _dump(row.s2),
                None if row.outcome is None else _dump(row.outcome),
                row.correlation,
            ),
        )

    def _sync_attach(
        self, conn: sqlite3.Connection, record_id: str, outcome: dict[str, Any]
    ) -> bool:
        cursor = conn.execute(
            "UPDATE shadow_records SET outcome = ? WHERE id = ?", (_dump(outcome), record_id)
        )
        return cursor.rowcount > 0

    def _sync_attach_correlated(
        self, conn: sqlite3.Connection, correlation: str, outcome: dict[str, Any]
    ) -> int:
        cursor = conn.execute(
            "UPDATE shadow_records SET outcome = ? WHERE correlation = ?",
            (_dump(outcome), correlation),
        )
        return cursor.rowcount

    def _sync_recent(self, conn: sqlite3.Connection, limit: int) -> tuple[ShadowRow, ...]:
        rows = conn.execute(
            "SELECT id, task, at, s1, s2, outcome, correlation FROM shadow_records "
            "ORDER BY at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return tuple(
            ShadowRow(
                id=row[0],
                task=row[1],
                at=datetime.fromisoformat(row[2]),
                s1=json.loads(row[3]),
                s2=json.loads(row[4]),
                outcome=None if row[5] is None else json.loads(row[5]),
                correlation=row[6],
            )
            for row in rows
        )
