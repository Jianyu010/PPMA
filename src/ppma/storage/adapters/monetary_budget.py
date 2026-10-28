"""Transactional, durable S2 monetary reservations for Dispatch and Space/day (#157).

An admission decision here is a durable reservation, not a provider guarantee: what one
physical attempt can be billed is still not proven by any adapter, so a cap is only ever as
good as the ceiling the owner reserved for it. Values are integer micro-USD, never floats.

It is wired to agent egress by ``bootstrap.money``: ``LedgerMonetary`` bridges this store to
HyperAgent's ``MonetaryLedger``, and ``MoneyAgent`` reserves every paid attempt here before it
is sent and settles it afterwards (#157 B2/B4).

Each reservation charges **both** its dispatch and its UTC admission day. An unresolved
cancellation retains its liability, including across restarts; a reservation can be
settled once with a known nonnegative cost (including confirmed zero-cost egress),
or explicitly released as known-unsent. All reads
and writes use SQLite's BEGIN IMMEDIATE / independent connections, not process locks.
"""

import contextlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from ppma.storage.adapters._sqlite_common import SqliteStoreBase, utc

MAX_MICRO_USD = (1 << 63) - 1
Status = Literal["pending", "unknown", "settled", "unsent"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS budget_dispatches (
    dispatch_id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    ceiling INTEGER NOT NULL CHECK (ceiling >= 0)
);
CREATE TABLE IF NOT EXISTS budget_days (
    space TEXT NOT NULL,
    utc_day TEXT NOT NULL,
    ceiling INTEGER NOT NULL CHECK (ceiling >= 0),
    PRIMARY KEY (space, utc_day)
);
CREATE TABLE IF NOT EXISTS budget_reservations (
    attempt_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL REFERENCES budget_dispatches(dispatch_id),
    space TEXT NOT NULL,
    utc_day TEXT NOT NULL,
    reserved INTEGER NOT NULL CHECK (reserved > 0),
    actual INTEGER,
    status TEXT NOT NULL CHECK (status IN ('pending', 'unknown', 'settled', 'unsent')),
    CHECK (actual IS NULL OR actual >= 0),
    CHECK ((status IN ('pending', 'unknown') AND actual IS NULL)
        OR (status = 'settled' AND actual IS NOT NULL AND actual >= 0)
        OR (status = 'unsent' AND actual IS NOT NULL AND actual = 0))
);
CREATE INDEX IF NOT EXISTS budget_reservations_day
    ON budget_reservations(space, utc_day);
CREATE INDEX IF NOT EXISTS budget_reservations_dispatch
    ON budget_reservations(dispatch_id)
"""


# Stable names are checked by _backup_copy.fingerprint before trusting O(1) revision reads.
# Each trigger writes in the SAME transaction as the budget row it tracks.
_REVISION_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS budget_rev_{table}_{event.lower()} "
    f"AFTER {event} ON {table} BEGIN "
    "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; END"
    for table in ("budget_days", "budget_dispatches", "budget_reservations")
    for event in ("INSERT", "UPDATE", "DELETE")
)


class MonetaryBudgetExhausted(RuntimeError):
    """Admission was refused before any provider call, with no charge."""


class MonetaryBudgetConflict(ValueError):
    """A reused id or changed limit contradicts an already-persisted obligation."""


@dataclass(frozen=True, slots=True)
class MoneyReservation:
    """Persisted attempt: unknown retains the original liability until reconciled."""

    attempt_id: str
    dispatch_id: str
    space: str
    utc_day: str
    reserved: int
    actual: int | None
    status: Status


@dataclass(frozen=True, slots=True)
class BudgetBalance:
    """Committed charges and outstanding liabilities, in micro-USD."""

    ceiling: int
    settled: int
    pending: int
    unknown: int

    @property
    def available(self) -> int:
        """Nonnegative remaining admission allowance; overage stays in settled."""
        return max(0, self.ceiling - self.settled - self.pending - self.unknown)


def _amount(amount: int, *, allow_zero: bool = False) -> int:
    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or amount < int(not allow_zero)
        or amount > MAX_MICRO_USD
    ):
        raise ValueError("budget amounts must be integer micro-USD within SQLite signed range")
    return amount


def _name(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value


def _reservation(row: tuple[Any, ...]) -> MoneyReservation:
    return MoneyReservation(
        attempt_id=str(row[0]),
        dispatch_id=str(row[1]),
        space=str(row[2]),
        utc_day=str(row[3]),
        reserved=int(row[4]),
        actual=int(row[5]) if row[5] is not None else None,
        status=cast(Status, str(row[6])),
    )


def _lookup(conn: sqlite3.Connection, attempt_id: str) -> MoneyReservation | None:
    row = conn.execute(
        "SELECT attempt_id, dispatch_id, space, utc_day, reserved, actual, status "
        "FROM budget_reservations WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()
    return _reservation(row) if row is not None else None


def _used(conn: sqlite3.Connection, where: str, params: tuple[str, ...]) -> int:
    # where is a fixed SQL fragment from the internal callers, never user data.
    # Only proven terminal states can release reserved liability. Invalid
    # legacy rows retain max(original reservation, reported actual).
    # Missing or nonpositive reserved is corrupt: charge the maximum so new
    # admission fails closed. Accumulate in Python to avoid SQLite SUM overflow.
    rows = conn.execute(
        f"SELECT CASE WHEN reserved IS NULL OR reserved <= 0 THEN {MAX_MICRO_USD} "
        "WHEN status = 'settled' AND actual IS NOT NULL AND actual >= 0 "
        "THEN actual WHEN status = 'unsent' AND actual = 0 THEN 0 "
        "ELSE MAX(reserved, COALESCE(actual, 0)) END "
        "FROM budget_reservations WHERE " + where,
        params,
    )
    return sum(int(row[0]) for row in rows)


def _balance(
    conn: sqlite3.Connection, where: str, params: tuple[str, ...], ceiling: int
) -> BudgetBalance:
    rows = conn.execute(
        # Classify every charged row into a reported liability bucket.
        # Invalid legacy/foreign rows count as unknown and retain at least
        # the original reservation or any larger reported actual.
        "SELECT CASE WHEN reserved IS NULL OR reserved <= 0 THEN 'unknown' "
        "WHEN status = 'pending' AND actual IS NULL THEN 'pending' "
        "WHEN status = 'settled' AND actual IS NOT NULL AND actual >= 0 THEN 'settled' "
        "WHEN status = 'unsent' AND actual = 0 THEN 'unsent' "
        "ELSE 'unknown' END, "
        f"CASE WHEN reserved IS NULL OR reserved <= 0 THEN {MAX_MICRO_USD} "
        "WHEN status = 'settled' AND actual IS NOT NULL AND actual >= 0 "
        "THEN actual WHEN status = 'unsent' AND actual = 0 THEN 0 "
        "ELSE MAX(reserved, COALESCE(actual, 0)) END "
        "FROM budget_reservations WHERE " + where,
        params,
    )
    amounts: dict[str, int] = {}
    for status, amount in rows:
        key = str(status)
        amounts[key] = amounts.get(key, 0) + int(amount)
    return BudgetBalance(
        ceiling=ceiling,
        settled=amounts.get("settled", 0),
        pending=amounts.get("pending", 0),
        unknown=amounts.get("unknown", 0),
    )


class SqliteMonetaryBudget(SqliteStoreBase):
    """Atomic reservation/settlement ledger, compatible with PPMA's SQLite file.

    Passing the existing PPMA SQLite path gives durability and transactions across processes.
    Budget-table revision tracking is migrated transactionally on connection, and the file
    carries the shared schema version (#157 B4), so this ledger — like the event and state
    stores — refuses one a newer PPMA wrote rather than reading obligations it cannot see.
    This adapter makes no claim about what a provider may bill: it holds the ceilings the owner
    configured (#157 B2/B4), and ``MoneyAgent`` is what reserves against them before egress.
    """

    _SCHEMA_SQL = _SCHEMA

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        connection: sqlite3.Connection | None = None,
        busy_timeout: float = 5.0,
    ) -> None:
        super().__init__(path, connection=connection, busy_timeout=busy_timeout)
        # The shared SQL initializer splits on ';', which would break trigger
        # bodies. Register the revision table/triggers in one atomic savepoint
        # instead; this also upgrades stores created before revision tracking.
        with self._db_lock:
            savepoint_started = False
            began = False
            try:
                # A deferred transaction that reads, then upgrades to a write, fails
                # at once with "database is locked" when another process holds the
                # write lock: SQLite skips the busy timeout to avoid a deadlock.
                # Take the write lock up front so the timeout applies.
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")
                    began = True
                self._conn.execute("SAVEPOINT ppma_budget_revision_setup")
                savepoint_started = True
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS budget_revision ("
                    "id INTEGER PRIMARY KEY CHECK (id = 1), "
                    "revision INTEGER NOT NULL CHECK (revision >= 0), "
                    "generation TEXT NOT NULL)"
                )
                # A foreign/partial revision table must not be silently repaired:
                # a write-cap ledger refuses an incompatible schema, while the
                # read-only backup fingerprint may hash its budget rows safely.
                columns = {
                    str(row[1]) for row in self._conn.execute("PRAGMA table_info(budget_revision)")
                }
                if not {"id", "revision", "generation"}.issubset(columns):
                    raise ValueError("incompatible budget_revision schema; budget writes refused")
                # Compare complete canonical DDL, not just trigger names.
                # SQLite removes IF NOT EXISTS when storing CREATE TRIGGER SQL.
                expected = {
                    f"budget_rev_{table}_{event}": (
                        table,
                        f"create trigger budget_rev_{table}_{event} "
                        f"after {event} on {table} begin "
                        "update budget_revision set revision = revision + 1 where id = 1; end",
                    )
                    for table in ("budget_days", "budget_dispatches", "budget_reservations")
                    for event in ("insert", "update", "delete")
                }
                installed = {
                    str(row[0]): (str(row[1]), " ".join(str(row[2]).lower().split()))
                    for row in self._conn.execute(
                        "SELECT name, tbl_name, sql FROM sqlite_master "
                        "WHERE type = 'trigger' AND name LIKE 'budget_rev_%'"
                    )
                    if row[2] is not None
                }
                invalid = [
                    name
                    for name, definition in expected.items()
                    if installed.get(name) != definition
                ]
                # This build recognizes one historical broken DDL: an inert
                # WHEN 0 trigger. Repair missing/known-broken triggers only.
                # An unfamiliar same-named trigger may belong to a newer
                # writer; replacing it would silently downgrade that writer's
                # tracking semantics. Refuse writes, but leave the schema
                # untouched so read-only backups can hash the full rows.
                unknown = [
                    name
                    for name in invalid
                    if name in installed
                    and installed[name]
                    != (
                        expected[name][0],
                        expected[name][1].replace(" begin ", " when 0 begin "),
                    )
                ]
                if unknown:
                    raise ValueError(
                        "unknown budget revision trigger; budget writes refused: "
                        + ", ".join(sorted(unknown))
                    )
                # Rotating generation on any repair preserves backups made
                # before a malformed/no-op trigger allowed untracked writes.
                old = self._conn.execute(
                    "SELECT revision FROM budget_revision WHERE id = 1"
                ).fetchone()
                repair = old is not None and bool(invalid)
                for name in invalid:
                    self._conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                self._conn.execute(
                    "INSERT OR IGNORE INTO budget_revision (id, revision, generation) "
                    "VALUES (1, 0, lower(hex(randomblob(16))))"
                )
                for statement in _REVISION_TRIGGERS:
                    self._conn.execute(statement)
                if repair:
                    self._conn.execute(
                        "UPDATE budget_revision SET revision = revision + 1, "
                        "generation = lower(hex(randomblob(16))) WHERE id = 1"
                    )
                self._conn.execute("RELEASE SAVEPOINT ppma_budget_revision_setup")
                if began:
                    self._conn.execute("COMMIT")
            except BaseException:
                # The SAVEPOINT itself can fail; no rollback is possible then.
                # Failed cleanup must never hide the original migration error.
                if savepoint_started:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute("ROLLBACK TO SAVEPOINT ppma_budget_revision_setup")
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute("RELEASE SAVEPOINT ppma_budget_revision_setup")
                if began:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute("ROLLBACK")
                # __init__ cannot return an owned connection to its caller.
                # Never close caller-injected SQLite connections.
                if self._owns_connection:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.close()
                raise

    async def reserve(
        self,
        space: str,
        dispatch_id: str,
        attempt_id: str,
        *,
        at: datetime,
        daily_ceiling: int,
        dispatch_ceiling: int,
        amount: int,
    ) -> MoneyReservation:
        """Atomically reserve one liability under *both* ceilings, or refuse with no mutation.

        Existing ceilings must match: a policy change needs an explicit audited migration,
        never an accidental ceiling reset by a concurrent caller.
        """
        _name(space, "space")
        _name(dispatch_id, "dispatch_id")
        _name(attempt_id, "attempt_id")
        _amount(daily_ceiling, allow_zero=True)
        _amount(dispatch_ceiling, allow_zero=True)
        _amount(amount)
        day = utc(at).date().isoformat()
        return await self._run(
            self._sync_reserve,
            space,
            dispatch_id,
            attempt_id,
            day,
            daily_ceiling,
            dispatch_ceiling,
            amount,
        )

    @staticmethod
    def _sync_reserve(
        conn: sqlite3.Connection,
        space: str,
        dispatch_id: str,
        attempt_id: str,
        day: str,
        daily_ceiling: int,
        dispatch_ceiling: int,
        amount: int,
    ) -> MoneyReservation:
        conn.execute("BEGIN IMMEDIATE")
        try:
            previous = _lookup(conn, attempt_id)
            if previous is not None:
                if (previous.space, previous.dispatch_id, previous.utc_day, previous.reserved) != (
                    space,
                    dispatch_id,
                    day,
                    amount,
                ):
                    raise MonetaryBudgetConflict("attempt_id reused with different reservation")
                # Do not silently change policy ceilings on idempotent replay either.
                SqliteMonetaryBudget._check_limits(
                    conn, space, dispatch_id, day, daily_ceiling, dispatch_ceiling
                )
                conn.execute("COMMIT")
                return previous
            conn.execute(
                "INSERT OR IGNORE INTO budget_days VALUES (?, ?, ?)", (space, day, daily_ceiling)
            )
            conn.execute(
                "INSERT OR IGNORE INTO budget_dispatches VALUES (?, ?, ?)",
                (dispatch_id, space, dispatch_ceiling),
            )
            SqliteMonetaryBudget._check_limits(
                conn, space, dispatch_id, day, daily_ceiling, dispatch_ceiling
            )
            if (
                _used(conn, "space = ? AND utc_day = ?", (space, day)) + amount > daily_ceiling
                or _used(conn, "dispatch_id = ?", (dispatch_id,)) + amount > dispatch_ceiling
            ):
                raise MonetaryBudgetExhausted("S2 dispatch or space/day cost budget exhausted")
            conn.execute(
                "INSERT INTO budget_reservations "
                "(attempt_id, dispatch_id, space, utc_day, reserved, actual, status) "
                "VALUES (?, ?, ?, ?, ?, NULL, 'pending')",
                (attempt_id, dispatch_id, space, day, amount),
            )
            created = _lookup(conn, attempt_id)
            assert created is not None
            conn.execute("COMMIT")
            return created
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    @staticmethod
    def _check_limits(
        conn: sqlite3.Connection, space: str, dispatch_id: str, day: str, daily: int, dispatch: int
    ) -> None:
        dispatch_row = conn.execute(
            "SELECT space, ceiling FROM budget_dispatches WHERE dispatch_id = ?", (dispatch_id,)
        ).fetchone()
        day_row = conn.execute(
            "SELECT ceiling FROM budget_days WHERE space = ? AND utc_day = ?", (space, day)
        ).fetchone()
        if (
            dispatch_row is None
            or day_row is None
            or str(dispatch_row[0]) != space
            or int(dispatch_row[1]) != dispatch
            or int(day_row[0]) != daily
        ):
            raise MonetaryBudgetConflict("dispatch ownership or ceiling changed")

    async def mark_unknown(self, attempt_id: str) -> MoneyReservation:
        """Keep the original liability after cancellation/ambiguous provider egress."""
        return await self._run(
            self._sync_finalize, _name(attempt_id, "attempt_id"), "unknown", None
        )

    async def settle(self, attempt_id: str, *, actual: int) -> MoneyReservation:
        """Settle verified provider cost, including zero (distinct from known-unsent)."""
        _amount(actual, allow_zero=True)
        return await self._run(
            self._sync_finalize, _name(attempt_id, "attempt_id"), "settled", actual
        )

    async def release_unsent(self, attempt_id: str) -> MoneyReservation:
        """Refund only a proven zero-egress pending attempt, not an unknown one."""
        return await self._run(self._sync_finalize, _name(attempt_id, "attempt_id"), "unsent", 0)

    @staticmethod
    def _sync_finalize(
        conn: sqlite3.Connection, attempt_id: str, status: Status, amount: int | None
    ) -> MoneyReservation:
        conn.execute("BEGIN IMMEDIATE")
        try:
            previous = _lookup(conn, attempt_id)
            if previous is None:
                raise KeyError(attempt_id)
            if previous.status == status and previous.actual == amount:
                conn.execute("COMMIT")
                return previous
            if previous.status in {"settled", "unsent"}:
                raise MonetaryBudgetConflict("a finalized charge cannot change")
            if status == "unsent" and previous.status == "unknown":
                raise MonetaryBudgetConflict("unknown egress cannot be refunded as unsent")
            if status == "unknown" and previous.status != "pending":
                raise MonetaryBudgetConflict("only pending egress can become unknown")
            conn.execute(
                "UPDATE budget_reservations SET status = ?, actual = ? WHERE attempt_id = ?",
                (status, amount, attempt_id),
            )
            updated = _lookup(conn, attempt_id)
            assert updated is not None
            conn.execute("COMMIT")
            return updated
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    async def get(self, attempt_id: str) -> MoneyReservation | None:
        """Read the durable status of an attempt (including unknown egress)."""
        return await self._run(_lookup, attempt_id)

    async def daily(self, space: str, *, at: datetime) -> BudgetBalance | None:
        """Read UTC-day spend, pending and unknown amounts for one Space."""
        return await self._run(
            self._sync_balance, "daily", _name(space, "space"), utc(at).date().isoformat()
        )

    async def dispatch(self, dispatch_id: str) -> BudgetBalance | None:
        """Read all-day charges/liabilities of one Dispatch."""
        return await self._run(
            self._sync_balance, "dispatch", _name(dispatch_id, "dispatch_id"), ""
        )

    @staticmethod
    def _sync_balance(
        conn: sqlite3.Connection, kind: str, key: str, day: str
    ) -> BudgetBalance | None:
        conn.execute("BEGIN")
        try:
            if kind == "daily":
                row = conn.execute(
                    "SELECT ceiling FROM budget_days WHERE space = ? AND utc_day = ?", (key, day)
                ).fetchone()
                return (
                    _balance(conn, "space = ? AND utc_day = ?", (key, day), int(row[0]))
                    if row is not None
                    else None
                )
            row = conn.execute(
                "SELECT ceiling FROM budget_dispatches WHERE dispatch_id = ?", (key,)
            ).fetchone()
            if row is None:
                return None
            return _balance(conn, "dispatch_id = ?", (key,), int(row[0]))

        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
