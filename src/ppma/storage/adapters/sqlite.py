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
import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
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
from ppma.storage.ports.write import AppendResult, CommitResult, ConflictError, StateChange
from ppma_contracts.envelope import Message

__all__ = ["SqliteEventLedger", "SqliteStateStore", "StorageClosedError", "max_ulid"]

_ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
"""A valid ULID: 26 Crockford characters whose 48-bit time part starts in ``0``-``7``."""

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_ID_JSON_FIELDS = frozenset(
    {
        "decision_id",
        "command_id",
        "statement_id",
        "item_id",
        "dispatch_id",
        "hub_id",
        "replica_id",
        "message_id",
        "id",
    }
)
"""JSON object keys whose string value is an id PPMA issues; no other string is read."""

_ID_KEY_PREFIXES = (
    "commands/",
    "decisions/",
    "dispatches/",
    "memory/items/",
    "memory/operations/",
    "surface/hubs/",
    "calibration/labels/",
)
"""State keys whose trailing path segment is an id PPMA issues."""

_TIME_JSON_FIELDS = frozenset({"at", "occurred_at", "recorded_at", "updated_at"})
"""JSON keys whose value bounds the take's clock range for the timestamp sanity check."""

_ONE_DAY_MS = 86_400_000
"""The slack above the take's latest instant a candidate ULID timestamp may still reach."""


def _json(value: object) -> Any:
    """Parse a stored JSON blob, or ``None`` when it is empty or not JSON."""
    if not value:
        return None
    try:
        return json.loads(str(value))
    except json.JSONDecodeError:
        return None


def _timestamp_ms(value: object) -> int | None:
    """The epoch milliseconds of an ISO-8601 aware timestamp, or ``None`` when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    return int(moment.timestamp() * 1000)


def _ids_in_json(value: Any) -> Iterator[str]:
    """Yield the values of the id fields (:data:`_ID_JSON_FIELDS`) nested anywhere in ``value``."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key in _ID_JSON_FIELDS and isinstance(item, str):
                yield item
            else:
                yield from _ids_in_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _ids_in_json(item)


def _times_in_json(value: Any) -> Iterator[str]:
    """Yield the values of the time fields (:data:`_TIME_JSON_FIELDS`) nested anywhere in a blob."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key in _TIME_JSON_FIELDS and isinstance(item, str):
                yield item
            else:
                yield from _times_in_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _times_in_json(item)


def _key_id(key: str) -> str | None:
    """The issued id a state key ends in, or ``None`` for a key that carries no id."""
    for prefix in _ID_KEY_PREFIXES:
        if key.startswith(prefix):
            return key[len(prefix) :]
    parts = key.split("/")
    if len(parts) == 4 and parts[0] == "memory" and parts[2] == "statements":
        return parts[3]
    return None


def max_ulid(path: str | os.PathLike[str]) -> str | None:
    """The lexicographically largest id PPMA issued in a take database, or ``None`` when none is.

    Reads only ids PPMA itself issues, never an arbitrary ULID-shaped string: the ledger's
    ``message_id`` column; state keys ending in an issued id (:data:`_ID_KEY_PREFIXES`, plus
    ``memory/<view>/statements/<id>``); and, nested anywhere in state values and ledger message
    JSON, only :data:`_ID_JSON_FIELDS`. A model provider request id recorded in provenance — e.g.
    ``02179196363590870224062686``, which is a valid Crockford string — is not an id PPMA issues
    and is ignored. A candidate must additionally decode to a time part no later than the latest
    instant the take records (its ``at``/``occurred_at`` fields and ``recorded_at``/``updated_at``
    columns) plus one day, so an absurd request id that merely sits in an id field is dropped too.
    On ``--resume`` bootstrap seeds the id factory after this value, so new ids sort after
    everything the take already issued (PPMA#227, PPMA#233).
    """
    if not os.path.exists(path):
        return None
    connection = sqlite3.connect(str(path))
    try:
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        found: list[str] = []
        ceiling_ms: int | None = None

        def raise_ceiling(value: object) -> None:
            nonlocal ceiling_ms
            moment = _timestamp_ms(value)
            if moment is not None and (ceiling_ms is None or moment > ceiling_ms):
                ceiling_ms = moment

        if "events" in tables:
            for (text,) in connection.execute("SELECT message_id FROM events"):
                if text:
                    found.append(str(text))
            for message_json, recorded_at in connection.execute(
                "SELECT message_json, recorded_at FROM events"
            ):
                parsed = _json(message_json)
                found.extend(_ids_in_json(parsed))
                for moment in _times_in_json(parsed):
                    raise_ceiling(moment)
                raise_ceiling(recorded_at)
        if "state" in tables:
            for key, value_json, updated_at, provenance_json in connection.execute(
                "SELECT key, value_json, updated_at, provenance_json FROM state"
            ):
                segment = _key_id(str(key))
                if segment is not None:
                    found.append(segment)
                for blob in (value_json, provenance_json):
                    parsed = _json(blob)
                    found.extend(_ids_in_json(parsed))
                    for moment in _times_in_json(parsed):
                        raise_ceiling(moment)
                raise_ceiling(updated_at)

        if ceiling_ms is not None:
            ceiling_ms += _ONE_DAY_MS
        valid = [value for value in found if _ULID.fullmatch(value) and _within(value, ceiling_ms)]
        return max(valid) if valid else None
    finally:
        connection.close()


def _within(value: str, ceiling_ms: int | None) -> bool:
    """Whether ``value``'s 48-bit timestamp is no later than ``ceiling_ms`` (or ``ceiling_ms`` is
    ``None``, which means unbounded)."""
    if ceiling_ms is None:
        return True
    decoded = 0
    for char in value:
        index = _CROCKFORD.find(char)
        if index < 0:
            return False
        decoded = (decoded << 5) | index
    return (decoded >> 80) <= ceiling_ms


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
            rows = conn.execute(
                f"SELECT {columns} FROM state WHERE space = ? AND substr(key, 1, ?) = ? "
                "ORDER BY key",
                (space, len(prefix), prefix),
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
                    conn.execute(
                        "DELETE FROM state WHERE space = ? AND key = ?", (space, change.key)
                    )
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
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise
        return CommitResult(
            version=new_version,
            records=tuple(sorted(written.values(), key=lambda record: record.key)),
        )


def _rollback(conn: sqlite3.Connection) -> None:
    """Roll back the open transaction, ignoring "no transaction is active"."""
    with contextlib.suppress(sqlite3.OperationalError):
        conn.execute("ROLLBACK")
