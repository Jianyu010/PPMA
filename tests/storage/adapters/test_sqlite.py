"""Durable SQLite storage adapters (PPMA#54, ADR-0018 §6 restart recovery).

Runs the backend-agnostic port suite from ``tests.storage.kit`` against the SQLite adapters,
then the SQLite-specific scenarios the ports alone do not cover: reopen durability, two instances
racing one file, lock contention, cross-connection ``follow`` and cancellation/close safety.
"""

import asyncio
import contextlib
import sqlite3
import threading
import time
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.storage.adapters.sqlite import (
    SqliteEventLedger,
    SqliteStateStore,
    StorageClosedError,
)
from ppma.storage.ports.read import CommitProvenance, LedgerEntry, StateRecord
from ppma.storage.ports.write import (
    AppendResult,
    BoundaryStore,
    BoundaryUnavailable,
    ConflictError,
    EventLedger,
    StateChange,
    StateStore,
)
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from tests.storage import kit

FIXED_TIME = datetime(2026, 10, 11, 12, 0, 0, tzinfo=UTC)


def _message(space: str, etype: str = "notes.page_saved") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=etype,
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=FIXED_TIME,
        payload={"nested": {"x": 1}},
    )


def _provenance(trigger: str = "msg:test") -> CommitProvenance:
    return CommitProvenance(
        actor="epistemic.commit",
        trigger=trigger,
        decision_id=None,
        basis=("msg:1", "memory/about_me/s1"),
        at=FIXED_TIME,
    )


# ---------------------------------------------------------------- port kit


async def _drive_ledger(check: Callable[[kit.LedgerFactory], Coroutine[Any, Any, None]]) -> None:
    created: list[SqliteEventLedger] = []

    def factory() -> EventLedger:
        store = SqliteEventLedger()
        created.append(store)
        return store

    try:
        await check(factory)
    finally:
        for store in created:
            await store.close()


async def _drive_state(check: Callable[[kit.StateFactory], Coroutine[Any, Any, None]]) -> None:
    created: list[SqliteStateStore] = []

    def factory() -> StateStore:
        store = SqliteStateStore()
        created.append(store)
        return store

    try:
        await check(factory)
    finally:
        for store in created:
            await store.close()


@pytest.mark.parametrize("check", kit.LEDGER_CHECKS, ids=[c.__name__ for c in kit.LEDGER_CHECKS])
def test_kit_event_ledger(check: Callable[[kit.LedgerFactory], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(_drive_ledger(check))


@pytest.mark.parametrize("check", kit.STATE_CHECKS, ids=[c.__name__ for c in kit.STATE_CHECKS])
def test_kit_state_store(check: Callable[[kit.StateFactory], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(_drive_state(check))


# ---------------------------------------------------------------- authorized boundary (§12.3)


def _drive_boundary_sync(check: kit.BoundaryCheck, tmp_path: Path) -> None:
    """Run one boundary scenario over a ledger and a state store sharing ONE SQLite file."""
    path = str(tmp_path / "boundary.db")

    async def drive() -> None:
        created: list[Any] = []

        def factory() -> tuple[EventLedger, StateStore, BoundaryStore]:
            # In production the two adapters are two objects over one file (§12.3), never one
            # object pretending to be both.
            ledger = SqliteEventLedger(path)
            state = SqliteStateStore(path)
            created.extend((ledger, state))
            return ledger, state, state

        try:
            await check(factory)
        finally:
            for store in created:
                await store.close()

    asyncio.run(drive())


@pytest.mark.parametrize(
    "check", kit.BOUNDARY_CHECKS, ids=[c.__name__ for c in kit.BOUNDARY_CHECKS]
)
def test_kit_boundary_store(check: kit.BoundaryCheck, tmp_path: Path) -> None:
    _drive_boundary_sync(check, tmp_path)


def test_boundary_without_the_ledger_in_the_same_file_is_refused(tmp_path: Path) -> None:
    """A boundary whose connection cannot see ``events`` must refuse, not guess (§12.3)."""

    async def scenario() -> None:
        state = SqliteStateStore(str(tmp_path / "state-only.db"))
        try:
            with pytest.raises(BoundaryUnavailable, match="events table"):
                await state.commit_with_boundary(
                    "space1",
                    lambda boundary: [StateChange(key="a", value={"boundary": boundary})],
                    _provenance(),
                )
            assert await state.version("space1") == 0
        finally:
            await state.close()

    asyncio.run(scenario())


def test_boundary_refuses_a_private_memory_database(tmp_path: Path) -> None:
    """Two ``:memory:`` adapters are two databases, so there is no shared order to read."""

    async def scenario() -> None:
        ledger = SqliteEventLedger(str(tmp_path / "ledger.db"))
        state = SqliteStateStore()
        try:
            await ledger.append("space1", _message("space1"))
            with pytest.raises(BoundaryUnavailable):
                await state.commit_with_boundary(
                    "space1",
                    lambda boundary: [StateChange(key="a", value={"boundary": boundary})],
                    _provenance(),
                )
        finally:
            await ledger.close()
            await state.close()

    asyncio.run(scenario())


def test_boundary_holds_the_write_lock_against_a_second_connection(tmp_path: Path) -> None:
    """No other connection may append between the boundary read and the state commit (§12.3).

    The state store takes ``BEGIN IMMEDIATE`` before reading the ledger's head, so a second
    connection's append — this process's own ledger adapter included — cannot commit until the
    state commit carrying that boundary has itself committed. The append is therefore the very
    next sequence, never one the boundary claimed to have already happened.
    """
    path = str(tmp_path / "boundary.db")
    space = "space1"
    inside_build = threading.Event()
    release_build = threading.Event()

    async def scenario() -> None:
        ledger = SqliteEventLedger(path)
        state = SqliteStateStore(path)
        try:
            await ledger.append(space, _message(space))
            await ledger.append(space, _message(space))

            def build(boundary: int) -> Sequence[StateChange]:
                # Runs inside the state store's transaction, with the write lock held.
                inside_build.set()
                assert release_build.wait(timeout=5.0)
                return [StateChange(key="mission_keys/x", value={"boundary": boundary})]

            committed = asyncio.create_task(state.commit_with_boundary(space, build, _provenance()))
            # Wait for ``build`` to run on the storage thread; the boundary is pinned by now.
            await asyncio.get_running_loop().run_in_executor(None, inside_build.wait, 5.0)
            assert inside_build.is_set()

            appended = asyncio.create_task(ledger.append(space, _message(space)))
            await asyncio.sleep(0.2)
            assert not appended.done(), "an append slipped inside the boundary transaction"

            release_build.set()
            result = await committed
            entry = await appended

            assert result.boundary == 2
            assert result.records[0].value == {"boundary": 2}
            assert entry.entry.seq == 3
            assert await ledger.head(space) == 3
        finally:
            release_build.set()
            await ledger.close()
            await state.close()

    asyncio.run(scenario())


# ---------------------------------------------------------------- durability / reopen


def test_reopen_preserves_records_versions_and_provenance(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")

    async def seed() -> None:
        ledger = SqliteEventLedger(path)
        state = SqliteStateStore(path)
        space = "space1"
        for _ in range(3):
            await ledger.append(space, _message(space))
        await state.commit(
            space,
            [StateChange(key="apps/calendar/manifest", value={"n": 1})],
            _provenance(),
        )
        await state.commit(
            space,
            [StateChange(key="dispatches/j1", value={"n": 2})],
            _provenance(trigger="dispatch:j1"),
        )
        await state.commit(
            space, [StateChange(key="apps/calendar/manifest", value=None)], _provenance()
        )
        await ledger.close()
        await state.close()

    async def verify() -> tuple[
        int, list[int], int, StateRecord | None, StateRecord | None, list[str]
    ]:
        ledger = SqliteEventLedger(path)
        state = SqliteStateStore(path)
        space = "space1"
        head = await ledger.head(space)
        seqs = [entry.seq for entry in await ledger.read(space, after=1, limit=10)]
        version = await state.version(space)
        manifest = await state.get(space, "apps/calendar/manifest")
        dispatch = await state.get(space, "dispatches/j1")
        keys = [record.key for record in await state.list(space)]
        await ledger.close()
        await state.close()
        return head, seqs, version, manifest, dispatch, keys

    asyncio.run(seed())
    head, seqs, version, manifest, dispatch, keys = asyncio.run(verify())
    assert head == 3
    assert seqs == [2, 3]
    assert version == 3
    assert manifest is None
    assert dispatch is not None
    assert dispatch.provenance == _provenance(trigger="dispatch:j1")
    assert keys == ["dispatches/j1"]


def test_reopen_preserves_message_payload_and_cursor(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def seed() -> Message:
        ledger = SqliteEventLedger(path, clock=lambda: FIXED_TIME)
        message = _message(space)
        await ledger.append(space, message)
        await ledger.close()
        return message

    async def verify(message: Message) -> LedgerEntry | None:
        ledger = SqliteEventLedger(path)
        try:
            return await ledger.get(space, message.id)
        finally:
            await ledger.close()

    message = asyncio.run(seed())
    entry = asyncio.run(verify(message))
    assert entry is not None
    assert entry.recorded_at == FIXED_TIME
    assert entry.message == message
    assert entry.message.payload == {"nested": {"x": 1}}


# ---------------------------------------------------------------- high-water mark (PPMA#233)


def _fixed_message(space: str, message_id: str) -> Message:
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type="notes.page_saved",
        space=space,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=FIXED_TIME,
        payload={"nested": {"x": 1}},
    )


# ---------------------------------------------------------------- two instances, one file


def test_two_instances_race_appends(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> list[int]:
        first = SqliteEventLedger(path)
        second = SqliteEventLedger(path)
        messages = [_message(space) for _ in range(50)]
        results = await asyncio.gather(
            *(first.append(space, message) for message in messages[:25]),
            *(second.append(space, message) for message in messages[25:]),
        )
        assert all(not result.duplicate for result in results)
        head = await first.head(space)
        seqs = [entry.seq for entry in await first.read(space, after=0, limit=100)]
        assert head == 50
        await first.close()
        await second.close()
        return seqs

    seqs = asyncio.run(scenario())
    assert sorted(seqs) == list(range(1, 51))
    assert len(set(seqs)) == 50


def test_two_instances_race_state_commits(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def commit(store: SqliteStateStore, key: str) -> tuple[str, int] | tuple[str, int, int]:
        try:
            result = await store.commit(
                space,
                [StateChange(key=key, value={"n": key})],
                _provenance(),
                expected_version=0,
            )
            return ("ok", result.version)
        except ConflictError as conflict:
            return ("conflict", conflict.expected, conflict.actual)

    async def scenario() -> tuple[Any, Any, int, list[str]]:
        first = SqliteStateStore(path)
        second = SqliteStateStore(path)
        outcomes = await asyncio.gather(commit(first, "a"), commit(second, "b"))
        version = await first.version(space)
        keys = [record.key for record in await first.list(space)]
        await first.close()
        await second.close()
        return outcomes[0], outcomes[1], version, keys

    first, second, version, keys = asyncio.run(scenario())
    statuses = {first[0], second[0]}
    assert statuses == {"ok", "conflict"}
    conflict = first if first[0] == "conflict" else second
    assert conflict[1] == 0
    assert conflict[2] == 1
    assert version == 1
    assert keys in (["a"], ["b"])


def test_lock_contention_waits_for_busy_timeout(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> tuple[int, float]:
        store = SqliteStateStore(path, busy_timeout=5.0)
        holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        commit = asyncio.ensure_future(
            store.commit(space, [StateChange(key="a", value={"n": 1})], _provenance())
        )
        await asyncio.sleep(0.2)
        holder.execute("COMMIT")
        result = await asyncio.wait_for(commit, timeout=5.0)
        elapsed = time.monotonic() - started
        holder.close()
        await store.close()
        return result.version, elapsed

    version, elapsed = asyncio.run(scenario())
    assert version == 1
    assert elapsed >= 0.15


def test_open_waits_for_a_released_write_lock_and_reaches_wal(tmp_path: Path) -> None:
    """A store opening while another connection writes waits, then still lands in WAL (#1133).

    ``PRAGMA journal_mode = WAL`` returns SQLITE_BUSY at once under a held write lock — the
    busy timeout does not apply to the journal-mode switch — so the switch used to be
    dropped silently: the store opened in rollback mode, where concurrent opens can starve
    the schema statements past the busy timeout. The open must wait for the release and the
    file must still reach WAL mode.
    """
    path = str(tmp_path / "ppma.db")

    async def scenario() -> tuple[float, str, int]:
        holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        holder.execute("PRAGMA busy_timeout = 5000")
        holder.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        opening = asyncio.ensure_future(asyncio.to_thread(SqliteStateStore, path, busy_timeout=5.0))
        await asyncio.sleep(0.5)
        holder.execute("COMMIT")
        store = await asyncio.wait_for(opening, timeout=10.0)
        elapsed = time.monotonic() - started
        result = await store.commit("space1", [StateChange(key="a", value={"n": 1})], _provenance())
        mode_reader = sqlite3.connect(path)
        mode = str(mode_reader.execute("PRAGMA journal_mode").fetchone()[0])
        mode_reader.close()
        holder.close()
        await store.close()
        return elapsed, mode, result.version

    elapsed, mode, version = asyncio.run(scenario())
    assert elapsed >= 0.4
    assert mode == "wal"
    assert version == 1


def test_open_wal_retry_sleep_stays_within_busy_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The WAL-switch retry sleeps never total more than the configured busy_timeout (#1216).

    ``PRAGMA journal_mode = WAL`` fails BUSY at once while another connection holds the
    write lock, and the retry backoff used to run its full fixed ~1.6s sleep schedule
    no matter how small the configured ``busy_timeout`` was. The open's total retry
    sleep must stay within the bound the store sets at connect. ``time.sleep`` is
    patched to record sleeps instead of passing time, so the assertion measures the
    schedule itself, not wall time.
    """
    path = str(tmp_path / "ppma.db")
    sleeps: list[float] = []

    def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("ppma.storage.adapters._sqlite_common.time.sleep", record_sleep)

    holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    holder.execute("PRAGMA busy_timeout = 5000")
    holder.execute("BEGIN IMMEDIATE")
    try:
        # The schema's BEGIN IMMEDIATE also meets the held lock and raises after its
        # own busy-handler wait; the recorded retry sleeps are what is asserted on.
        with contextlib.suppress(sqlite3.Error):
            SqliteStateStore(path, busy_timeout=0.05)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert sleeps
    assert sum(sleeps) <= 0.05


def test_contended_open_waits_about_busy_timeout_in_total(tmp_path: Path) -> None:
    """A contended open gives up after about busy_timeout, not retries plus a second wait (#1216).

    The WAL-switch retries spend part of the budget; the schema's ``BEGIN IMMEDIATE`` used to
    wait a full ``busy_timeout`` of its own after them, so the open blocked about twice as long.
    With a 0.4s timeout that was ~0.38s of retries plus ~0.4s; one deadline keeps it near 0.4s.
    """
    path = str(tmp_path / "ppma.db")
    holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    start = time.monotonic()
    try:
        with pytest.raises(sqlite3.OperationalError):
            SqliteStateStore(path, busy_timeout=0.4)
        elapsed = time.monotonic() - start
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert elapsed < 0.6


class _SlowBeginConnection(sqlite3.Connection):
    """Injected connection whose BEGIN IMMEDIATE takes 0.5s, like a lock wait; records timeouts."""

    timeouts: dict[str, int]

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        statement = sql.strip().upper()
        if statement in ("BEGIN IMMEDIATE", "COMMIT"):
            self.timeouts[statement] = super().execute("PRAGMA busy_timeout").fetchone()[0]
        if statement == "BEGIN IMMEDIATE":
            time.sleep(0.5)
        return super().execute(sql, parameters)


def test_schema_commit_waits_only_what_begin_left(tmp_path: Path) -> None:
    """The COMMIT's lock wait is what is left of the open's deadline after BEGIN's (#1216).

    A rollback-journal COMMIT needs an exclusive lock and waits under the busy handler too; the
    remaining budget used to be installed once, so BEGIN and COMMIT could each spend all of it.
    """
    conn = sqlite3.connect(
        str(tmp_path / "ppma.db"),
        check_same_thread=False,
        isolation_level=None,
        factory=_SlowBeginConnection,
    )
    conn.timeouts = {}
    SqliteStateStore(connection=conn, busy_timeout=1.0)
    assert conn.timeouts["BEGIN IMMEDIATE"] > 900
    assert conn.timeouts["COMMIT"] <= 520
    conn.close()


def test_open_restores_the_configured_busy_timeout(tmp_path: Path) -> None:
    """The schema phase's shortened wait does not stick: later statements wait the full timeout."""
    store = SqliteStateStore(str(tmp_path / "ppma.db"), busy_timeout=2.0)
    assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 2000
    store._conn.close()


class _CommitLockedConnection(sqlite3.Connection):
    """Injected connection whose COMMIT fails like a lock that outlived the busy handler (#1216)."""

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        if sql.strip().upper() == "COMMIT":
            raise sqlite3.OperationalError("database is locked")
        return super().execute(sql, parameters)


def test_failed_schema_commit_rolls_back_and_raises(tmp_path: Path) -> None:
    """A schema COMMIT that fails leaves the constructor's transaction rolled back (#1216).

    The final COMMIT of the schema transaction used to sit outside the try that rolls
    the constructor's ``BEGIN IMMEDIATE`` back, so a locked COMMIT escaped with the
    connection still mid-transaction. The constructor must raise and afterwards leave
    ``in_transaction`` false.
    """
    path = str(tmp_path / "ppma.db")
    conn = sqlite3.connect(
        path, check_same_thread=False, isolation_level=None, factory=_CommitLockedConnection
    )
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        SqliteStateStore(connection=conn)
    assert conn.in_transaction is False
    conn.close()


# ---------------------------------------------------------------- failed open cleanup (#1232)


def test_failed_open_closes_the_connection_it_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store whose open fails closes the connection it opened itself (#1232).

    The constructor's setup (pragmas, WAL switch, schema) used to propagate its error
    leaving the connection the store had opened still holding its file descriptor.
    The store must close what it opened itself, then re-raise.
    """
    path = str(tmp_path / "ppma.db")
    holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    real_connect = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def capture_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr("ppma.storage.adapters._sqlite_common.sqlite3.connect", capture_connect)
    try:
        with pytest.raises(sqlite3.OperationalError):
            SqliteStateStore(path, busy_timeout=0.05)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        opened[0].execute("SELECT 1")


def test_failed_open_leaves_an_injected_connection_open(tmp_path: Path) -> None:
    """A failed open never closes an injected connection: it stays the caller's (#1232)."""
    path = str(tmp_path / "ppma.db")
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            SqliteStateStore(connection=conn, busy_timeout=0.05)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert conn.execute("SELECT 1").fetchone() == (1,)
    assert conn.in_transaction is False
    conn.close()


class _RollbackRecordingConnection(sqlite3.Connection):
    """Injected connection whose COMMIT fails and which records the wait ROLLBACK runs under."""

    timeouts: dict[str, int]

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        statement = sql.strip().upper()
        if statement == "COMMIT":
            raise sqlite3.OperationalError("database is locked")
        if statement == "ROLLBACK":
            self.timeouts["ROLLBACK"] = super().execute("PRAGMA busy_timeout").fetchone()[0]
        return super().execute(sql, parameters)


def test_rollback_after_a_failed_commit_runs_at_the_configured_busy_timeout(
    tmp_path: Path,
) -> None:
    """The ROLLBACK after a failed schema COMMIT runs under the configured busy_timeout (#1232).

    The rollback used to inherit the deadline-shortened wait installed for the COMMIT,
    so a rollback that needed the busy handler was starved by whatever the open's
    budget had left. The configured ``busy_timeout`` must be restored first.
    """
    conn = sqlite3.connect(
        str(tmp_path / "ppma.db"),
        check_same_thread=False,
        isolation_level=None,
        factory=_RollbackRecordingConnection,
    )
    conn.timeouts = {}
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        SqliteStateStore(connection=conn, busy_timeout=2.0)
    assert conn.timeouts["ROLLBACK"] == 2000
    assert conn.in_transaction is False
    conn.close()


# ---------------------------------------------------------------- busy_timeout validation (#1245)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0], ids=["nan", "inf", "negative"])
def test_bad_busy_timeout_is_rejected_before_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: float
) -> None:
    """A non-finite or negative busy_timeout raises ValueError before any connect (#1245).

    The value used to reach ``sqlite3.connect`` first: NaN then raised ``ValueError`` and
    infinity ``OverflowError`` at the millisecond conversion — both leaking the connection
    just opened — and a negative timeout silently configured no wait at all. The
    constructor must reject the value up front, without opening anything.
    """
    path = str(tmp_path / "ppma.db")
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def record_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        calls.append((args, kwargs))
        raise AssertionError("sqlite3.connect must not run for a bad busy_timeout")

    monkeypatch.setattr("ppma.storage.adapters._sqlite_common.sqlite3.connect", record_connect)
    with pytest.raises(ValueError, match="busy_timeout must be a finite, non-negative"):
        SqliteStateStore(path, busy_timeout=bad)
    assert calls == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0], ids=["nan", "inf", "negative"])
def test_bad_busy_timeout_leaves_an_injected_connection_usable(tmp_path: Path, bad: float) -> None:
    """A bad busy_timeout raises before anything touches an injected connection (#1245).

    The connection stays the caller's, exactly as in a failed open (#1232): it must remain
    usable and transaction-free after the rejected constructor returns.
    """
    conn = sqlite3.connect(str(tmp_path / "ppma.db"), check_same_thread=False, isolation_level=None)
    with pytest.raises(ValueError, match="busy_timeout must be a finite, non-negative"):
        SqliteStateStore(connection=conn, busy_timeout=bad)
    assert conn.execute("SELECT 1").fetchone() == (1,)
    assert conn.in_transaction is False
    conn.close()


def test_zero_busy_timeout_stays_valid(tmp_path: Path) -> None:
    """``busy_timeout=0`` (never wait) is legitimate and still constructs (#1245)."""
    store = SqliteStateStore(str(tmp_path / "ppma.db"), busy_timeout=0.0)
    assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 0
    store._conn.close()


# ---------------------------------------------------------------- follow across connections


def test_follow_catches_other_connection_and_own_append(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> tuple[int, int]:
        reader = SqliteEventLedger(path, poll_interval=0.02)
        writer = SqliteEventLedger(path)
        stream = reader.follow(space)
        first_pull: asyncio.Task[LedgerEntry] = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        await writer.append(space, _message(space))
        first = await asyncio.wait_for(first_pull, timeout=2.0)

        second_pull: asyncio.Task[LedgerEntry] = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.02)
        await reader.append(space, _message(space))
        second = await asyncio.wait_for(second_pull, timeout=0.5)

        await reader.close()
        await writer.close()
        return first.seq, second.seq

    assert asyncio.run(scenario()) == (1, 2)


# ---------------------------------------------------------------- cancellation / close


def test_close_awaits_outstanding_append(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> int:
        ledger = SqliteEventLedger(path)
        holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        pending = asyncio.ensure_future(ledger.append(space, _message(space)))
        await asyncio.sleep(0.1)
        closing = asyncio.ensure_future(ledger.close())
        await asyncio.sleep(0.05)
        holder.execute("COMMIT")
        holder.close()
        result = await asyncio.wait_for(pending, timeout=5.0)
        assert isinstance(result, AppendResult)
        await asyncio.wait_for(closing, timeout=5.0)

        reopened = SqliteEventLedger(path)
        head = await reopened.head(space)
        await reopened.close()
        return head

    assert asyncio.run(scenario()) == 1


def test_close_rejects_new_operations_and_follow_cancels(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> None:
        ledger = SqliteEventLedger(path, poll_interval=0.02)
        state = SqliteStateStore(path)
        stream = ledger.follow(space)
        follower: asyncio.Task[LedgerEntry] = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        follower.cancel()
        with pytest.raises(asyncio.CancelledError):
            await follower

        await ledger.close()
        await state.close()
        with pytest.raises(StorageClosedError):
            await ledger.append(space, _message(space))
        with pytest.raises(StorageClosedError):
            await state.commit(space, [StateChange(key="a", value={"n": 1})], _provenance())

    asyncio.run(scenario())


def test_cancelled_append_leaves_consistent_state(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")
    space = "space1"

    async def scenario() -> int:
        ledger = SqliteEventLedger(path)
        holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        pending = asyncio.ensure_future(ledger.append(space, _message(space)))
        await asyncio.sleep(0.1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        holder.execute("COMMIT")
        holder.close()
        await asyncio.sleep(0.2)
        await asyncio.wait_for(ledger.close(), timeout=5.0)

        reopened = SqliteEventLedger(path)
        head = await reopened.head(space)
        seqs = [entry.seq for entry in await reopened.read(space, after=0, limit=100)]
        await reopened.close()
        assert seqs == list(range(1, head + 1))
        return head

    head = asyncio.run(scenario())
    assert head in (0, 1)


def test_cancelled_close_still_finishes_cleanup(tmp_path: Path) -> None:
    path = str(tmp_path / "ppma.db")

    async def scenario() -> None:
        ledger = SqliteEventLedger(path)
        holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        pending = asyncio.create_task(ledger.append("space1", _message("space1")))
        await asyncio.sleep(0.05)
        closing = asyncio.create_task(ledger.close())
        await asyncio.sleep(0.05)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        holder.execute("COMMIT")
        holder.close()
        await pending
        await asyncio.wait_for(ledger.close(), timeout=2.0)
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            ledger._conn.execute("SELECT 1")

    asyncio.run(scenario())


def test_naive_clock_is_rejected_without_writes() -> None:
    naive = datetime(2026, 10, 11)

    async def scenario() -> None:
        ledger = SqliteEventLedger(clock=lambda: naive)
        state = SqliteStateStore(clock=lambda: naive)
        try:
            with pytest.raises(ValueError, match="timezone-aware"):
                await ledger.append("space1", _message("space1"))
            with pytest.raises(ValueError, match="timezone-aware"):
                await state.commit("space1", [StateChange(key="a", value={"n": 1})], _provenance())
            assert await ledger.head("space1") == 0
            assert await state.version("space1") == 0
            assert await state.list("space1") == []
        finally:
            await ledger.close()
            await state.close()

    asyncio.run(scenario())
