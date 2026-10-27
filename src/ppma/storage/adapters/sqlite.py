"""Durable SQLite adapters for the ``EventLedger`` and ``StateStore`` ports (PPMA#54).

The two stores the scheduler/surface restart recovery needs (ADR-0018 §6) persisted to one SQLite
file with the exact existing ports and no core change. Both accept the same ``path`` so a single
file holds the append-only ledger and the versioned state; each adapter owns its own connection, so
separate instances (and processes) can race the same file, serialized by SQLite.

``path`` defaults to a per-instance in-memory database (the port kit uses this); a file path makes
records, versions, cursors and provenance survive a reopen. Timestamps are timezone-aware UTC and
``Message`` is stored as JSON; every read returns independent values. Blocking ``sqlite3`` work runs
through ``asyncio.to_thread`` (see ``_sqlite_common``); call :meth:`close` or use ``async with``.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from ppma.storage.adapters._sqlite_common import (
    SqliteStoreBase,
    StorageClosedError,
    dump_provenance,
    load_provenance,
    utc,
)
from ppma.storage.ports.read import CommitProvenance, LedgerEntry, StateRecord
from ppma.storage.ports.write import (
    AppendResult,
    BoundaryCommitResult,
    BoundaryUnavailable,
    CommitResult,
    ConflictError,
    StateChange,
)
from ppma_contracts.envelope import Message

__all__ = ["SCHEMA_VERSION", "SqliteEventLedger", "SqliteStateStore", "StorageClosedError"]

SCHEMA_VERSION = 1
"""The stores' table layout, recorded in a backup's manifest (#461). Bump it with the startup
migration that brings an older file up to date; a backup of a newer schema is refused."""

_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    space TEXT NOT NULL,
    seq INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    message_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (space, seq),
    UNIQUE (space, message_id)
)
"""

_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS state (
    space TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    PRIMARY KEY (space, key)
);
CREATE TABLE IF NOT EXISTS space_versions (
    space TEXT PRIMARY KEY,
    version INTEGER NOT NULL
)
"""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _entry_from_row(space: str, row: Sequence[Any]) -> LedgerEntry:
    return LedgerEntry(
        space=space,
        seq=int(row[0]),
        message=Message.model_validate_json(str(row[1])),
        recorded_at=datetime.fromisoformat(str(row[2])),
    )


class SqliteEventLedger(SqliteStoreBase):
    """SQLite-backed, append-only, per-space event ledger (``EventLedger``).

    ``append`` is idempotent on ``message.id`` within a space and assigns ``seq`` atomically under
    ``BEGIN IMMEDIATE``, so concurrent appends from this or another connection stay gapless.
    ``follow`` replays ``seq > after``, then wakes on a local append or a bounded poll that also
    catches writes from other connections; the consumer cancels it.
    """

    _SCHEMA_SQL = _LEDGER_SCHEMA

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        connection: sqlite3.Connection | None = None,
        clock: Callable[[], datetime] | None = None,
        poll_interval: float = 0.05,
        busy_timeout: float = 5.0,
    ) -> None:
        self._clock = clock if clock is not None else _utcnow
        self._poll_interval = poll_interval
        self._wakeups: dict[str, asyncio.Event] = {}
        super().__init__(path, connection=connection, busy_timeout=busy_timeout)

    def _wakeup(self, space: str) -> asyncio.Event:
        event = self._wakeups.get(space)
        if event is None:
            event = asyncio.Event()
            self._wakeups[space] = event
        return event

    async def get(self, space: str, message_id: str) -> LedgerEntry | None:
        return await self._run(self._sync_get, space, message_id)

    async def read(self, space: str, *, after: int = 0, limit: int = 100) -> Sequence[LedgerEntry]:
        return await self._run(self._sync_read, space, after, limit)

    async def head(self, space: str) -> int:
        return await self._run(self._sync_head, space)

    async def append(self, space: str, message: Message) -> AppendResult:
        result = await self._run(self._sync_append, space, message)
        if not result.duplicate:
            self._wakeup(space).set()
        return result

    def follow(self, space: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        """Replay then tail ``space``; never ends on its own (the consumer cancels)."""

        async def stream() -> AsyncIterator[LedgerEntry]:
            cursor = after
            while True:
                entries = await self.read(space, after=cursor, limit=100)
                for entry in entries:
                    cursor = entry.seq
                    yield entry
                if entries:
                    continue
                wakeup = self._wakeup(space)
                try:
                    await asyncio.wait_for(wakeup.wait(), timeout=self._poll_interval)
                except TimeoutError:
                    pass
                finally:
                    wakeup.clear()

        return stream()

    def _sync_get(
        self, conn: sqlite3.Connection, space: str, message_id: str
    ) -> LedgerEntry | None:
        row = conn.execute(
            "SELECT seq, message_json, recorded_at FROM events WHERE space = ? AND message_id = ?",
            (space, message_id),
        ).fetchone()
        return _entry_from_row(space, row) if row is not None else None

    def _sync_read(
        self, conn: sqlite3.Connection, space: str, after: int, limit: int
    ) -> list[LedgerEntry]:
        rows = conn.execute(
            "SELECT seq, message_json, recorded_at FROM events "
            "WHERE space = ? AND seq > ? ORDER BY seq LIMIT ?",
            (space, after, limit),
        ).fetchall()
        return [_entry_from_row(space, row) for row in rows]

    def _sync_head(self, conn: sqlite3.Connection, space: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE space = ?", (space,)
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def _sync_append(self, conn: sqlite3.Connection, space: str, message: Message) -> AppendResult:
        if message.space != space:
            raise ValueError(
                f"message.space {message.space!r} does not match ledger space {space!r}"
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT seq, message_json, recorded_at FROM events "
                "WHERE space = ? AND message_id = ?",
                (space, message.id),
            ).fetchone()
            if row is not None:
                conn.execute("COMMIT")
                return AppendResult(entry=_entry_from_row(space, row), duplicate=True)
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE space = ?", (space,)
            ).fetchone()
            seq = int(seq_row[0]) if seq_row is not None else 1
            recorded_at = utc(self._clock())
            conn.execute(
                "INSERT INTO events (space, seq, message_id, message_json, recorded_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (space, seq, message.id, message.model_dump_json(), recorded_at.isoformat()),
            )
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise
        entry = LedgerEntry(
            space=space,
            seq=seq,
            message=message.model_copy(deep=True),
            recorded_at=recorded_at,
        )
        return AppendResult(entry=entry, duplicate=False)


def _prefix_upper(prefix: str) -> str | None:
    """Exclusive upper bound of a literal Unicode prefix (no LIKE wildcards)."""
    for index in range(len(prefix) - 1, -1, -1):
        point = ord(prefix[index])
        if point < 0x10FFFF:
            # Surrogate code points cannot be stored as UTF-8 SQLite TEXT.
            successor = 0xE000 if point == 0xD7FF else point + 1
            return prefix[:index] + chr(successor)
    return None


class SqliteStateStore(SqliteStoreBase):
    """SQLite-backed authoritative current-state store (``StateStore``).

    ``commit`` is all-or-nothing under ``BEGIN IMMEDIATE``: an ``expected_version`` mismatch or an
    empty change set rolls back with no version bump and no writes; a successful commit increments
    the space version once and returns the written records in key order. ``value=None`` deletes.
    """

    _SCHEMA_SQL = _STATE_SCHEMA

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        connection: sqlite3.Connection | None = None,
        clock: Callable[[], datetime] | None = None,
        busy_timeout: float = 5.0,
    ) -> None:
        self._clock = clock if clock is not None else _utcnow
        super().__init__(path, connection=connection, busy_timeout=busy_timeout)

    async def get(self, space: str, key: str) -> StateRecord | None:
        return await self._run(self._sync_get, space, key)

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return await self._run(self._sync_list, space, prefix)

    async def version(self, space: str) -> int:
        return await self._run(self._sync_version, space)

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        return await self._run(self._sync_commit, space, changes, provenance, expected_version)

    async def commit_with_boundary(
        self,
        space: str,
        build: Callable[[int], Sequence[StateChange]],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> BoundaryCommitResult:
        """``BoundaryStore`` over the event ledger's table in this same SQLite file (§12.3).

        ``BEGIN IMMEDIATE`` takes the write lock before the boundary is read, so no other
        connection — this process's ledger adapter included — can append until the state commit
        that carries the boundary has itself committed. The boundary is therefore exact, not a
        guess, and a caller must not derive one from ``head`` in a separate step.
        """
        return await self._run(
            self._sync_commit_with_boundary, space, build, provenance, expected_version
        )

    def _record_from_row(self, space: str, row: Sequence[Any]) -> StateRecord:
        return StateRecord(
            space=space,
            key=str(row[0]),
            value=json.loads(str(row[1])),
            version=int(row[2]),
            updated_at=datetime.fromisoformat(str(row[3])),
            provenance=load_provenance(str(row[4])),
        )

    def _sync_get(self, conn: sqlite3.Connection, space: str, key: str) -> StateRecord | None:
        row = conn.execute(
            "SELECT key, value_json, version, updated_at, provenance_json FROM state "
            "WHERE space = ? AND key = ?",
            (space, key),
        ).fetchone()
        return self._record_from_row(space, row) if row is not None else None

    def _sync_list(
        self, conn: sqlite3.Connection, space: str, prefix: str
    ) -> Sequence[StateRecord]:
        columns = "key, value_json, version, updated_at, provenance_json"
        if prefix:
            # A literal prefix is a BINARY-key range; substr(key, ...) scans the space's
            # entire history. The existing (space, key) primary key can seek both bounds.
            upper = _prefix_upper(prefix)
            bound = " AND key < ?" if upper is not None else ""
            params = (space, prefix, upper) if upper is not None else (space, prefix)
            rows = conn.execute(
                f"SELECT {columns} FROM state WHERE space = ? AND key >= ?{bound} ORDER BY key",
                params,
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {columns} FROM state WHERE space = ? ORDER BY key", (space,)
            ).fetchall()
        return [self._record_from_row(space, row) for row in rows]

    def _sync_version(self, conn: sqlite3.Connection, space: str) -> int:
        row = conn.execute(
            "SELECT version FROM space_versions WHERE space = ?", (space,)
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def _sync_commit(
        self,
        conn: sqlite3.Connection,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        expected_version: int | None,
    ) -> CommitResult:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = self._sync_write(conn, space, changes, provenance, expected_version)
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise
        return result

    def _sync_commit_with_boundary(
        self,
        conn: sqlite3.Connection,
        space: str,
        build: Callable[[int], Sequence[StateChange]],
        provenance: CommitProvenance,
        expected_version: int | None,
    ) -> BoundaryCommitResult:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Refuse a stale decision before anything else, so it neither runs ``build`` nor
            # consumes a boundary (``_sync_write`` re-checks inside the same transaction).
            current = self._sync_version(conn, space)
            if expected_version is not None and expected_version != current:
                raise ConflictError(expected=expected_version, actual=current)
            boundary = self._sync_ledger_head(conn, space)
            changes = tuple(build(boundary))
            result = self._sync_write(conn, space, changes, provenance, expected_version)
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise
        return BoundaryCommitResult(
            version=result.version, records=result.records, boundary=boundary
        )

    def _sync_ledger_head(self, conn: sqlite3.Connection, space: str) -> int:
        """The ledger's highest committed ``seq``; the caller holds the write lock."""
        try:
            row = conn.execute("SELECT MAX(seq) FROM events WHERE space = ?", (space,)).fetchone()
        except sqlite3.OperationalError as error:
            raise BoundaryUnavailable(
                "commit_with_boundary needs the event ledger in the same SQLite file (this "
                "connection cannot see an events table); point both adapters at one path"
            ) from error
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _sync_write(
        self,
        conn: sqlite3.Connection,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        expected_version: int | None,
    ) -> CommitResult:
        """Validate and write inside an ALREADY OPEN transaction; the caller begins and commits."""
        current = self._sync_version(conn, space)
        if expected_version is not None and expected_version != current:
            raise ConflictError(expected=expected_version, actual=current)
        if not changes:
            raise ValueError("commit requires at least one change")
        new_version = current + 1
        stamp = utc(self._clock())
        provenance_json = dump_provenance(provenance)
        written: dict[str, StateRecord] = {}
        for change in changes:
            if change.value is None:
                conn.execute("DELETE FROM state WHERE space = ? AND key = ?", (space, change.key))
                written.pop(change.key, None)
                continue
            value = copy.deepcopy(dict(change.value))
            conn.execute(
                "INSERT INTO state (space, key, value_json, version, updated_at, "
                "provenance_json) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(space, key) DO UPDATE SET value_json = excluded.value_json, "
                "version = excluded.version, updated_at = excluded.updated_at, "
                "provenance_json = excluded.provenance_json",
                (
                    space,
                    change.key,
                    json.dumps(value, separators=(",", ":")),
                    new_version,
                    stamp.isoformat(),
                    provenance_json,
                ),
            )
            written[change.key] = StateRecord(
                space=space,
                key=change.key,
                value=value,
                version=new_version,
                updated_at=stamp,
                provenance=provenance,
            )
        conn.execute(
            "INSERT INTO space_versions (space, version) VALUES (?, ?) "
            "ON CONFLICT(space) DO UPDATE SET version = excluded.version",
            (space, new_version),
        )
        return CommitResult(
            version=new_version,
            records=tuple(sorted(written.values(), key=lambda record: record.key)),
        )


def _rollback(conn: sqlite3.Connection) -> None:
    """Roll back the open transaction, ignoring "no transaction is active"."""
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("ROLLBACK")
