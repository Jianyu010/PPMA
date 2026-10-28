"""Shared connection lifecycle and JSON helpers for the SQLite storage adapters.

Not a port implementation: the public ``EventLedger`` and ``StateStore`` adapters live in
``ppma.storage.adapters.sqlite``. This module keeps the blocking/threading/locking machinery in one
place so the adapters stay focused on SQL and the cancellation-safety rules are stated once.

Threading model: the public API is async and every ``sqlite3`` call runs off the event loop through
``asyncio.to_thread``. A per-instance ``asyncio.Lock`` serializes one adapter's operations; a
``threading.Lock`` guards the raw connection (SQLite serialized mode, belt and braces). In-flight
thread futures are tracked so ``close`` can wait for them even when the awaiting task was cancelled,
and never closes the connection under a running statement.
"""

import asyncio
import contextlib
import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self, TypeVar

from ppma.storage.ports.read import CommitProvenance

_T = TypeVar("_T")

_WAL_SWITCH_RETRY_DELAYS: tuple[float, ...] = (0.01, 0.02, 0.05, 0.1, 0.2, 0.4, 0.8)
"""Backoff between WAL-switch retries (#1133). ``PRAGMA journal_mode = WAL`` can return
SQLITE_BUSY at once, regardless of ``busy_timeout``, while another connection holds the
database; these sleeps bound the total retry window to ~1.6s, further capped by the
connection's ``busy_timeout`` (#1216)."""


def _is_busy(exc: sqlite3.Error) -> bool:
    """Whether ``exc`` is a BUSY-class error (primary code SQLITE_BUSY, #1133)."""
    return (exc.sqlite_errorcode & 0xFF) == sqlite3.SQLITE_BUSY


SCHEMA_VERSION = 2
"""The shared PPMA SQLite layout (#461, #157 B4).

1 — ``events``, ``state`` and ``space_versions``.
2 — the build that stamped the file knows the System-2 budget obligations (``budget_days``,
``budget_dispatches`` and ``budget_reservations``, created by ``SqliteMonetaryBudget`` when it
first opens the file, plus the revision that tracks them), which is :data:`BUDGET_LAYOUT`. A
file stamped 2 must not be read by a build that knows only 1: the obligations in it are money
already promised, and an older build would read the file happily while spending as if nothing
had been promised.

The version lives in the file itself (``PRAGMA user_version``), is stamped transactionally with
the schema, and a backup records the version of the copy it holds (read from that copy, not from
this constant). A file that reads 0 predates the stamp: its schema is this build's older layout,
which the idempotent DDL below brings up to date.
"""

BUDGET_LAYOUT = 2
"""The first layout that carries the System-2 budget obligations (#157 B4).

A file from before the stamp can already hold them — a build wrote the tables and never stamped
the file — and a backup of it must name the layout that reads the money, not merely whatever its
header says. This constant, not :data:`SCHEMA_VERSION`, is that minimum: after a later layout
change raises the current constant, a backup of such a file still names the oldest layout that
can read it, so the build that reads layout 2 is not locked out of a backup it can read (#157
B4, F6).
"""


class StorageClosedError(RuntimeError):
    """An operation was attempted after ``close()`` had run."""


class StorageSchemaError(RuntimeError):
    """The file's layout is newer than this build's: refusing to read what it cannot understand.

    Raised instead of opening a database a newer PPMA wrote (#157 B4). Opening it read-write
    would apply this build's older DDL over a newer layout; reading it would let this build
    spend past budget obligations it cannot see. Both are worse than an explicit refusal.
    """


def utc(value: datetime) -> datetime:
    """Normalize ``value`` to timezone-aware UTC at the storage edge."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("storage timestamps must be timezone-aware")
    return value.astimezone(UTC)


def dump_provenance(provenance: CommitProvenance) -> str:
    """Serialize a ``CommitProvenance`` to JSON with a UTC ISO-8601 timestamp."""
    return json.dumps(
        {
            "actor": provenance.actor,
            "trigger": provenance.trigger,
            "decision_id": provenance.decision_id,
            "basis": list(provenance.basis),
            "at": utc(provenance.at).isoformat(),
        },
        separators=(",", ":"),
    )


def load_provenance(raw: str) -> CommitProvenance:
    """Rebuild a ``CommitProvenance`` from the JSON written by :func:`dump_provenance`."""
    data = json.loads(raw)
    return CommitProvenance(
        actor=data["actor"],
        trigger=data["trigger"],
        decision_id=data["decision_id"],
        basis=tuple(data["basis"]),
        at=datetime.fromisoformat(data["at"]),
    )


class SqliteStoreBase:
    """Connection owner with an explicit async lifecycle, shared by the SQLite adapters.

    Subclasses set ``_SCHEMA_SQL`` (semicolon-separated DDL, applied idempotently on connect) and
    provide synchronous ``_sync_*`` methods run through :meth:`_run`. ``path`` defaults to a
    per-instance in-memory database; pass a file path (the same one to several adapters) for
    durability. An injected ``connection`` is caller-owned and is **not** closed here — not on
    :meth:`close`, and not when the open itself fails: a failed setup closes only a connection
    the store opened itself, then re-raises.

    Constructing a store may block for up to about ``busy_timeout`` seconds in total: the
    WAL-switch retry sleeps are capped by it and the schema's lock wait gets only what they left
    (#1216).
    """

    _SCHEMA_SQL: str = ""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        connection: sqlite3.Connection | None = None,
        busy_timeout: float = 5.0,
    ) -> None:
        # Reject a bad timeout before anything is opened (#1245): NaN raised ValueError and
        # infinity OverflowError only at the millisecond conversion below — past the connect,
        # outside the cleanup try, leaking the connection — and a negative one silently meant
        # no wait at all.
        if not math.isfinite(busy_timeout) or busy_timeout < 0:
            raise ValueError(
                f"busy_timeout must be a finite, non-negative number of seconds, "
                f"got {busy_timeout!r}"
            )
        self._busy_timeout_ms = int(busy_timeout * 1000)
        self._owns_connection = connection is None
        if connection is None:
            db_path = ":memory:" if path is None else str(path)
            # timeout installs the busy handler before the first statement runs, so the
            # pragmas, the WAL switch and the schema below all wait under it (#1133).
            connection = sqlite3.connect(
                db_path,
                check_same_thread=False,
                isolation_level=None,
                timeout=busy_timeout,
            )
        self._conn = connection
        self._db_lock = threading.Lock()
        self._gate = asyncio.Lock()
        self._close_task: asyncio.Task[None] | None = None
        self._inflight: set[asyncio.Future[Any]] = set()
        self._closed = False
        # One deadline for the whole open (#1216): each schema statement waits only what is
        # left of it, then later statements get the full timeout back.
        deadline = time.monotonic() + busy_timeout
        try:
            with self._db_lock:
                self._conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
                self._conn.execute("PRAGMA foreign_keys = ON")
                # A newer layout is refused before anything writes to the file (#157 B4, F1):
                # the WAL switch below persists in the header, so a refused open must not get
                # that far. `_create_schema` re-checks inside its transaction to close the race.
                self._refuse_newer_schema()
                self._switch_to_wal(busy_timeout)
                try:
                    self._create_schema(deadline)
                finally:
                    self._conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        except BaseException:
            # A failed open must not leak what it opened (#1232): close the store's own
            # connection — never an injected one, which stays the caller's — then re-raise.
            if self._owns_connection:
                with contextlib.suppress(sqlite3.Error):
                    self._close_connection()
            raise

    def _switch_to_wal(self, busy_timeout: float) -> None:
        """Switch to WAL, retrying BUSY with a backoff bounded by ``busy_timeout`` (#1133, #1216).

        The journal-mode switch needs exclusive access and can return SQLITE_BUSY at
        once, regardless of ``busy_timeout``, while another connection holds the
        database — typically several processes opening one fresh file. Dropping the
        switch there used to leave the file in rollback mode, where concurrent opens
        starve each other's schema statements past the busy timeout. Retry a bounded
        number of times — the fixed schedule totals ~1.6s — but stop once the
        cumulative sleep would exceed the connection's configured ``busy_timeout``
        (0 means no retry sleep), so an open blocks at most about ``busy_timeout``;
        other failures (in-memory databases, filesystems without WAL support) stay
        suppressed, either mode works.
        """
        delays = _WAL_SWITCH_RETRY_DELAYS
        slept = 0.0
        while True:
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.DatabaseError as exc:
                if not delays or not _is_busy(exc):
                    return
                if slept + delays[0] > busy_timeout:
                    return
                time.sleep(delays[0])
                slept += delays[0]
                delays = delays[1:]

    def _wait_at_most(self, deadline: float) -> None:
        """Let the next statement's busy handler wait only until ``deadline`` (#1216)."""
        remaining = max(0.0, deadline - time.monotonic())
        self._conn.execute(f"PRAGMA busy_timeout = {int(remaining * 1000)}")

    def _create_schema(self, deadline: float) -> None:
        """Apply ``_SCHEMA_SQL`` inside one BEGIN IMMEDIATE transaction (#1133).

        Plain autocommit DDL reads the schema and only then upgrades each statement to
        a write lock, so under contention every statement risks the upgrade path SQLite
        refuses at once (it skips the busy handler to avoid a read/write deadlock) and
        burns its own wait. BEGIN IMMEDIATE takes the write lock up front — through the
        busy handler — before any schema read, and one wait covers the whole schema. An
        injected connection that is already inside a transaction keeps it: the DDL joins
        the caller's transaction, which stays theirs to commit. Each statement that can wait
        for a lock (BEGIN, the DDL, a rollback-journal COMMIT) waits only what is left of
        ``deadline``, so the waits together stay within the open's budget (#1216) — except
        the failure-path ROLLBACK, which runs under the configured ``busy_timeout``
        restored first, so a rollback that needs the busy handler is not starved by what
        the open spent (#1232).
        """
        began = False
        if not self._conn.in_transaction:
            self._wait_at_most(deadline)
            self._conn.execute("BEGIN IMMEDIATE")
            began = True
        try:
            self._wait_at_most(deadline)
            written = self._refuse_newer_schema()
            for statement in self._SCHEMA_SQL.split(";"):
                if statement.strip():
                    self._wait_at_most(deadline)
                    self._conn.execute(statement)
            self._stamp_schema(written)
            if began:
                self._wait_at_most(deadline)
                self._conn.execute("COMMIT")
        except BaseException:
            if began:
                # The configured wait comes back before the ROLLBACK: it must not run
                # under the deadline-shortened busy_timeout the COMMIT waited under (#1232).
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
            raise

    def _refuse_newer_schema(self) -> int:
        """The file's layout version, refusing one this build cannot read (#157 B4).

        Read once before the journal-mode switch — the first thing that writes to the file — so
        a refused open leaves a newer file exactly as it was, then again inside the schema
        transaction, so a file replaced between the two reads is still caught. A newer layout is
        not something this build may touch, and refusing here says which versions are involved
        instead of failing later on a statement it cannot parse.
        """
        written = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if written > SCHEMA_VERSION:
            raise StorageSchemaError(
                f"this database was written with storage schema {written}; this PPMA reads up "
                f"to {SCHEMA_VERSION} — open it with the PPMA that wrote it, or a later one"
            )
        return written

    def _stamp_schema(self, written: int) -> None:
        """Record this build's layout once the schema above is applied (#157 B4).

        Stamped in the DDL's own transaction, so a file never claims a version whose tables a
        failed commit rolled back. A backup's manifest names the same number, and that is what
        refuses a restore into a build that reads less than the file needs.
        """
        if written < SCHEMA_VERSION:
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    async def _run(self, fn: Callable[..., _T], *args: Any) -> _T:
        """Run synchronous ``fn(conn, *args)`` in a worker thread, serialized and close-safe.

        The result is shielded from cancellation so the worker always finishes; the future stays
        tracked until it truly completes, so ``close`` cannot tear the connection down under it.
        """
        if self._closed:
            raise StorageClosedError("storage adapter is closed")
        async with self._gate:
            if self._closed:
                raise StorageClosedError("storage adapter is closed")
            future = asyncio.ensure_future(asyncio.to_thread(self._guarded, fn, *args))
            self._inflight.add(future)
            future.add_done_callback(self._settle)
            return await asyncio.shield(future)

    def _settle(self, future: asyncio.Future[Any]) -> None:
        # A cancelled caller's shield drops its callback, so nobody would read the worker's
        # error and the loop would report it as never retrieved (#1614); read it here.
        self._inflight.discard(future)
        if not future.cancelled():
            future.exception()

    def _guarded(self, fn: Callable[..., _T], *args: Any) -> _T:
        with self._db_lock:
            return fn(self._conn, *args)

    async def close(self) -> None:
        """Finish cleanup even if one caller cancels; all callers await the same close."""
        if self._close_task is None:
            # No suspension between rejecting new work and publishing the cleanup task.
            self._closed = True
            self._close_task = asyncio.create_task(self._finish_close())
        await asyncio.shield(self._close_task)

    async def _finish_close(self) -> None:
        async with self._gate:
            while self._inflight:
                pending = tuple(self._inflight)
                await asyncio.gather(*pending, return_exceptions=True)
                # gather on already-completed futures need not yield to their done callbacks.
                # Drain what we awaited explicitly rather than spinning until discard runs.
                self._inflight.difference_update(pending)
            if self._owns_connection:
                await asyncio.to_thread(self._close_connection)

    def _close_connection(self) -> None:
        with self._db_lock:
            self._conn.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()
