"""Durable local state for the runtime: command records, policy, stream cursor and outbox.

One stdlib ``sqlite3`` file at ``store_path``. A terminal command's outcome envelope is written in
the same transaction as its terminal marker and its outbox row, so a crash can never leave an
applied command without a recoverable outcome (ARCHITECTURE.md §2). App events share that outbox:
``enqueue_message`` writes an envelope on the caller's open transaction, so a state change and its
event commit together. The store is synchronous and is only ever touched from the runtime's single
event loop, so it needs no locking of its own.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ppma_contracts.manifest import PolicyEntry, PolicyOrigin


class CommandState(StrEnum):
    """Lifecycle of a durable command record (AGENTS.md §6.5)."""

    NEW = "new"
    ASKING = "asking"
    STARTED = "started"
    TERMINAL = "terminal"


@dataclass(frozen=True)
class CommandRecord:
    """One durable command row, including the stored outcome once terminal."""

    space: str
    command_id: str
    type: str
    state: CommandState
    command_json: str
    executed_args: str | None
    path: str | None
    expires_at: str | None
    outcome_id: str | None
    outcome_json: str | None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    space         TEXT NOT NULL,
    command_id    TEXT NOT NULL,
    type          TEXT NOT NULL,
    state         TEXT NOT NULL,
    command_json  TEXT NOT NULL,
    executed_args TEXT,
    path          TEXT,
    expires_at    TEXT,
    outcome_id    TEXT,
    outcome_json  TEXT,
    PRIMARY KEY (space, command_id)
);
CREATE TABLE IF NOT EXISTS policy (
    tool       TEXT PRIMARY KEY,
    threshold  REAL NOT NULL,
    always_ask INTEGER NOT NULL,
    pinned     INTEGER NOT NULL,
    origin     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    space      TEXT NOT NULL,
    payload    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_space_seq ON outbox (space, seq);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _to_record(row: sqlite3.Row) -> CommandRecord:
    return CommandRecord(
        space=row["space"],
        command_id=row["command_id"],
        type=row["type"],
        state=CommandState(row["state"]),
        command_json=row["command_json"],
        executed_args=row["executed_args"],
        path=row["path"],
        expires_at=row["expires_at"],
        outcome_id=row["outcome_id"],
        outcome_json=row["outcome_json"],
    )


class Store:
    """The runtime's durable state, backed by a single sqlite3 file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(commands)")}
        for column in ("executed_args", "path"):
            # A store from before #551 lacks these columns; add them in place.
            if column not in columns:
                self._conn.execute(f"ALTER TABLE commands ADD COLUMN {column} TEXT")
                self._conn.commit()

    def close(self) -> None:
        """Close the underlying connection."""
        self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a unit of work in one sqlite transaction, yielding the connection.

        Raises ``RuntimeError`` when a transaction is already open (nesting is not supported).
        Any ``BaseException`` rolls the transaction back and propagates; otherwise it commits. This
        is how an app creates its own tables and writes its own state in the runtime's file, and how
        the runtime commits a local effect together with its terminal outcome.
        """
        if self._conn.in_transaction:
            raise RuntimeError("a transaction is already open; nesting is not supported")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    # ---------------------------------------------------------------- commands

    def insert_command_if_absent(
        self,
        space: str,
        command_id: str,
        type_: str,
        state: CommandState,
        command_json: str,
        expires_at: str | None,
    ) -> bool:
        """Insert a fresh command row; return ``False`` when ``(space, command_id)`` exists."""
        with self._conn:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO commands "
                "(space, command_id, type, state, command_json, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (space, command_id, type_, state.value, command_json, expires_at),
            )
        return cursor.rowcount == 1

    def get_command(self, space: str, command_id: str) -> CommandRecord | None:
        """Return the command row for ``(space, command_id)``, or ``None``."""
        row = self._conn.execute(
            "SELECT * FROM commands WHERE space = ? AND command_id = ?",
            (space, command_id),
        ).fetchone()
        return _to_record(row) if row is not None else None

    def claim(
        self,
        space: str,
        command_id: str,
        from_state: CommandState,
        to_state: CommandState,
        executed_args: str | None = None,
        path: str | None = None,
    ) -> bool:
        """Atomically move a command from ``from_state`` to ``to_state``.

        Returns ``False`` when the command is no longer in ``from_state`` (another path, e.g. the
        expiry sweep or a concurrent confirmation, already took it). Every step that acts on a
        command claims it first, so no command is acted on twice. ``executed_args`` and ``path``,
        when given, record what a claim to ``started`` is about to run — the edited args of a
        confirmed modify, and the route the command took — atomically with the claim, so a crash
        mid-effect recovers what was actually executed and how it got there (#551).
        """
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE commands SET state = ?, executed_args = ?, path = ? "
                "WHERE space = ? AND command_id = ? AND state = ?",
                (to_state.value, executed_args, path, space, command_id, from_state.value),
            )
        return cursor.rowcount == 1

    def record_terminal(
        self,
        space: str,
        command_id: str,
        outcome_id: str,
        outcome_json: str,
        expected: CommandState,
    ) -> bool:
        """Atomically persist the terminal marker and enqueue the outbox outcome.

        One transaction: a crash cannot leave a terminal command without its stored outcome, nor
        an outbox row without its command terminal. Only a command still in ``expected`` becomes
        terminal; otherwise nothing is written and ``False`` is returned, so a command never gets
        a second outcome.
        """
        with self.transaction() as conn:
            return self.write_terminal(conn, space, command_id, outcome_id, outcome_json, expected)

    def write_terminal(
        self,
        conn: sqlite3.Connection,
        space: str,
        command_id: str,
        outcome_id: str,
        outcome_json: str,
        expected: CommandState,
    ) -> bool:
        """Write the terminal marker and enqueue the outbox row on ``conn``, without committing.

        Must run inside a caller-owned transaction (see :meth:`transaction`), so a local effect and
        its outcome commit together. Returns ``False``, writing nothing, unless the command is still
        in ``expected``.
        """
        cursor = conn.execute(
            "UPDATE commands SET state = ?, outcome_id = ?, outcome_json = ? "
            "WHERE space = ? AND command_id = ? AND state = ?",
            (
                CommandState.TERMINAL.value,
                outcome_id,
                outcome_json,
                space,
                command_id,
                expected.value,
            ),
        )
        if cursor.rowcount != 1:
            return False
        self.enqueue_message(conn, outcome_id, space, outcome_json)
        return True

    def insert_terminal_if_absent(
        self,
        conn: sqlite3.Connection,
        space: str,
        command_id: str,
        type_: str,
        command_json: str,
        expires_at: str | None,
        outcome_id: str,
        outcome_json: str,
    ) -> bool:
        """Insert an already-terminal command row on ``conn``, without committing or enqueueing.

        For a command handled outside this store (an earlier app version, #1725): a redelivery
        replays the stored outcome. Returns ``False``, writing nothing, when the row exists.
        """
        cursor = conn.execute(
            "INSERT OR IGNORE INTO commands (space, command_id, type, state, command_json, "
            "expires_at, outcome_id, outcome_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                space,
                command_id,
                type_,
                CommandState.TERMINAL.value,
                command_json,
                expires_at,
                outcome_id,
                outcome_json,
            ),
        )
        return cursor.rowcount == 1

    def commands_in_state(self, state: CommandState) -> list[CommandRecord]:
        """Return every command currently in ``state``, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM commands WHERE state = ? ORDER BY rowid", (state.value,)
        ).fetchall()
        return [_to_record(row) for row in rows]

    # ---------------------------------------------------------------- outbox

    def enqueue_message(
        self, conn: sqlite3.Connection, message_id: str, space: str, payload_json: str
    ) -> None:
        """Enqueue one envelope for delivery on ``conn``, without committing.

        Events and ``command.outcome`` payloads share this outbox; ``message_id`` is the
        envelope's own ``id``, so a retried delivery keeps the same id. Must run inside a
        caller-owned transaction (see :meth:`transaction`), so a state change commits with its
        event.
        """
        conn.execute(
            "INSERT OR IGNORE INTO outbox (message_id, space, payload) VALUES (?, ?, ?)",
            (message_id, space, payload_json),
        )

    def requeue_message(self, message_id: str, space: str, payload_json: str) -> None:
        """Re-enqueue a stored envelope for redelivery (terminal command replay)."""
        with self._conn:
            self.enqueue_message(self._conn, message_id, space, payload_json)

    def pending_messages(
        self,
        *,
        space: str | None = None,
        limit: int | None = None,
        through_seq: int | None = None,
    ) -> list[tuple[int, str, str, str]]:
        """Undelivered envelopes in sequence order; optionally one bounded space snapshot."""
        clauses: list[str] = []
        parameters: list[str | int] = []
        if space is not None:
            clauses.append("space = ?")
            parameters.append(space)
        if through_seq is not None:
            clauses.append("seq <= ?")
            parameters.append(through_seq)
        query = "SELECT seq, message_id, space, payload FROM outbox"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY seq"
        if limit is not None:
            if limit < 1:
                raise ValueError("outbox limit must be positive")
            query += " LIMIT ?"
            parameters.append(limit)
        rows = self._conn.execute(query, parameters).fetchall()
        return [(row["seq"], row["message_id"], row["space"], row["payload"]) for row in rows]

    def outbox_head(self, space: str) -> int:
        """Latest queued sequence for one space, or zero for an empty outbox."""
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM outbox WHERE space = ?", (space,)
        ).fetchone()
        return int(row[0])

    def delete_messages(self, sequences: Iterable[int]) -> None:
        """Acknowledge one delivered batch atomically; never delete newly appended rows."""
        with self.transaction() as conn:
            conn.executemany("DELETE FROM outbox WHERE seq = ?", ((seq,) for seq in sequences))

    def delete_message(self, seq: int) -> None:
        """Drop an outbox row once its POST succeeded."""
        self.delete_messages((seq,))

    # ---------------------------------------------------------------- policy

    def seed_policy(self, entries: Iterable[PolicyEntry]) -> None:
        """Seed policy rows, refreshing rows still at ``origin: default``.

        A manifest default that changed on an upgrade must reach a row the user has never moved;
        a ``learned`` or ``user`` row keeps its threshold (ADR-0045 point 2). A pinned row is left
        alone whatever its origin: AGENTS.md invariant 11 is absolute.
        """
        with self._conn:
            for entry in entries:
                self._conn.execute(
                    "INSERT INTO policy (tool, threshold, always_ask, pinned, origin) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(tool) DO UPDATE SET threshold = excluded.threshold "
                    "WHERE policy.origin = 'default' AND policy.pinned = 0",
                    (
                        entry.tool,
                        entry.threshold,
                        int(entry.always_ask),
                        int(entry.pinned),
                        entry.origin.value,
                    ),
                )

    def get_policy(self, tool: str) -> PolicyEntry | None:
        """Return the policy entry for ``tool``, or ``None`` when the table has no row."""
        row = self._conn.execute("SELECT * FROM policy WHERE tool = ?", (tool,)).fetchone()
        if row is None:
            return None
        return PolicyEntry(
            tool=row["tool"],
            threshold=row["threshold"],
            always_ask=bool(row["always_ask"]),
            pinned=bool(row["pinned"]),
            origin=PolicyOrigin(row["origin"]),
        )

    def all_policy(self) -> list[PolicyEntry]:
        """Return every policy entry, ordered by tool name."""
        rows = self._conn.execute("SELECT * FROM policy ORDER BY tool").fetchall()
        return [
            PolicyEntry(
                tool=row["tool"],
                threshold=row["threshold"],
                always_ask=bool(row["always_ask"]),
                pinned=bool(row["pinned"]),
                origin=PolicyOrigin(row["origin"]),
            )
            for row in rows
        ]

    def upsert_policy(self, entry: PolicyEntry) -> None:
        """Insert or replace a policy entry."""
        with self._conn:
            self.write_policy(self._conn, entry)

    def write_policy(self, conn: sqlite3.Connection, entry: PolicyEntry) -> None:
        """Insert or replace a policy entry on ``conn``, without committing.

        Must run inside a caller-owned transaction (see :meth:`transaction`), so a batch of seeded
        learned rows commits together.
        """
        conn.execute(
            "INSERT INTO policy (tool, threshold, always_ask, pinned, origin) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(tool) DO UPDATE SET "
            "threshold = excluded.threshold, always_ask = excluded.always_ask, "
            "pinned = excluded.pinned, origin = excluded.origin",
            (
                entry.tool,
                entry.threshold,
                int(entry.always_ask),
                int(entry.pinned),
                entry.origin.value,
            ),
        )

    # ---------------------------------------------------------------- kv / cursor

    def get_value(self, key: str) -> str | None:
        """Return a key/value setting, or ``None``."""
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else None

    def set_value(self, key: str, value: str) -> None:
        """Set a key/value setting."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # ---------------------------------------------------------------- pairing identity

    def prepare_install(
        self,
        space: str,
        ppma_url: str,
        on_new_install: Callable[[sqlite3.Connection], None] | None = None,
    ) -> bool:
        """Remember the linked PPMA install and isolate data on a move to another install.

        The app may enqueue events before its first link; preserve them. Only a *different*
        previously linked URL makes old commands, outcomes and pending events unsafe to send.
        The app's sensing reset hook shares this transaction; if it refuses, nothing is cleared
        or rebound. Policy and the monotonically increasing id counter are app-owned, not tied
        to a PPMA install. Unlink deliberately keeps this identity for the next link.

        Returns whether this is a switch between previously linked installs. A reinstall at the
        same loopback URL cannot be distinguished without a stable install ID from PPMA (#554).
        """
        key = f"linked_install:{space}"
        with self.transaction() as conn:
            row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            previous = str(row["value"]) if row is not None else None
            changed = previous is not None and previous != ppma_url
            if changed:
                conn.execute("DELETE FROM commands WHERE space = ?", (space,))
                conn.execute("DELETE FROM outbox WHERE space = ?", (space,))
                conn.execute("DELETE FROM kv WHERE key = ?", (f"last_event_id:{space}",))
                if on_new_install is not None:
                    on_new_install(conn)
            conn.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, ppma_url),
            )
        return changed

    # ---------------------------------------------------------------- id counter

    def id_counter(self, app: str) -> int:
        """The persisted deterministic-id counter for ``app`` (0 for a fresh store).

        A restarted app seeds its :class:`ppma_bridge.sdk.ids.IdSource` from this, so it continues
        above the ids it already minted instead of reusing a fresh-process counter.
        """
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", (f"id_counter:{app}",)
        ).fetchone()
        return int(row["value"]) if row is not None else 0

    def set_id_counter(self, app: str, value: int) -> None:
        """Persist the deterministic-id counter, joining any open transaction.

        ``set_id_counter`` is called on every id mint. When a transaction is open (the runtime or an
        app is committing state) the write joins it, so the counter commits with the work the id
        belongs to; otherwise it commits immediately. A rolled-back transaction rolls the counter
        back with it, so an id that was never committed may be minted again later.
        """
        key = f"id_counter:{app}"
        if self._conn.in_transaction:
            self._conn.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
        else:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO kv (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)),
                )

    def get_last_event_id(self, space: str) -> str | None:
        """Return the last processed SSE cursor for ``space``, or ``None``."""
        return self.get_value(f"last_event_id:{space}")

    def set_last_event_id(self, space: str, event_id: str) -> None:
        """Persist the last processed SSE cursor for ``space``."""
        self.set_value(f"last_event_id:{space}", event_id)

    def clear_last_event_id(self, space: str) -> None:
        """Forget a previous PPMA install's SSE resume cursor for ``space``."""
        with self._conn:
            self._conn.execute("DELETE FROM kv WHERE key = ?", (f"last_event_id:{space}",))
