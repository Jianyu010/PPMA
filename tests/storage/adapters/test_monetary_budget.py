"""S2 durable money-budget admission: offline concurrent and failure regressions (#157)."""

import asyncio
from collections.abc import Coroutine
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.storage.adapters.monetary_budget import (
    MAX_MICRO_USD,
    MonetaryBudgetConflict,
    MonetaryBudgetExhausted,
    MoneyReservation,
    SqliteMonetaryBudget,
)

NOW = datetime(2026, 10, 18, 23, 59, tzinfo=UTC)


def _reserve(
    ledger: SqliteMonetaryBudget,
    attempt: str,
    *,
    space: str = "s1",
    dispatch: str = "d1",
    at: datetime = NOW,
    daily: int = 100,
    limit: int = 100,
    amount: int = 60,
) -> Coroutine[Any, Any, MoneyReservation]:
    return ledger.reserve(
        space, dispatch, attempt, at=at, daily_ceiling=daily, dispatch_ceiling=limit, amount=amount
    )


def test_daily_race_between_two_dispatches_and_connections(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path) as first, SqliteMonetaryBudget(path) as second:
            outcomes = await asyncio.gather(
                _reserve(first, "a", dispatch="d1", amount=70),
                _reserve(second, "b", dispatch="d2", amount=70),
                return_exceptions=True,
            )
            assert sum(not isinstance(item, Exception) for item in outcomes) == 1
            assert sum(isinstance(item, MonetaryBudgetExhausted) for item in outcomes) == 1
            balance = await first.daily("s1", at=NOW)
            assert balance is not None
            assert (balance.pending, balance.available) == (70, 30)

    asyncio.run(scenario())


def test_dispatch_race_across_two_connections(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path) as first, SqliteMonetaryBudget(path) as second:
            results = await asyncio.gather(
                _reserve(first, "a", amount=60, daily=200),
                _reserve(second, "b", amount=60, daily=200),
                return_exceptions=True,
            )
            assert sum(isinstance(item, MonetaryBudgetExhausted) for item in results) == 1
            balance = await first.dispatch("d1")
            assert balance is not None
            assert balance.pending == 60

    asyncio.run(scenario())


def test_release_and_second_reservation_are_atomic(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path) as first, SqliteMonetaryBudget(path) as second:
            await _reserve(first, "a", amount=100)
            # Races may admit B after the refund, or refuse before it; never overspend.
            outcomes = await asyncio.gather(
                first.release_unsent("a"),
                _reserve(second, "b", amount=100),
                return_exceptions=True,
            )
            assert isinstance(outcomes[0], MoneyReservation)
            assert outcomes[0].status == "unsent"
            balance = await first.daily("s1", at=NOW)
            assert balance is not None
            assert balance.pending in (0, 100)
            assert balance.settled == 0
            assert balance.available >= 0
            if isinstance(outcomes[1], Exception):
                assert isinstance(outcomes[1], MonetaryBudgetExhausted)
                await _reserve(second, "b", amount=100)
            again = await first.daily("s1", at=NOW)
            assert again is not None
            assert again.pending == 100

    asyncio.run(scenario())


def test_idempotent_reopen_and_conflicting_duplicate(tmp_path: Path) -> None:
    path = tmp_path / "ppma.sqlite"

    async def seed() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            first = await _reserve(ledger, "a")
            assert await _reserve(ledger, "a") == first
            await ledger.settle("a", actual=30)

    async def reopen() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            first = await _reserve(ledger, "a")
            assert first.status == "settled"
            assert first.actual == 30
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert balance.available == 70
            with pytest.raises(MonetaryBudgetConflict):
                await _reserve(ledger, "a", amount=20)
            with pytest.raises(MonetaryBudgetConflict):
                await ledger.settle("a", actual=40)

    asyncio.run(seed())
    asyncio.run(reopen())


@pytest.mark.parametrize("terminal", ["settled", "unsent"])
def test_sqlite_rejects_terminal_rows_with_unknown_actual(tmp_path: Path, terminal: str) -> None:
    """Raw SQL and future migrations must not silently finalize an unknown charge."""
    import sqlite3

    path = tmp_path / "ppma.sqlite"

    async def scenario() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "a")
            connection = sqlite3.connect(path)
            try:
                with pytest.raises(sqlite3.IntegrityError):
                    connection.execute(
                        "UPDATE budget_reservations SET status = ?, actual = NULL "
                        "WHERE attempt_id = ?",
                        (terminal, "a"),
                    )
                connection.rollback()
            finally:
                connection.close()
            outstanding = await ledger.get("a")
            assert outstanding is not None
            assert (outstanding.status, outstanding.actual) == ("pending", None)
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert (balance.pending, balance.available) == (60, 40)

    asyncio.run(scenario())


@pytest.mark.parametrize("legacy_status", ["settled", "unsent"])
def test_legacy_null_terminal_cost_keeps_reservation_liability(
    tmp_path: Path, legacy_status: str
) -> None:
    """A historical weak CHECK must not crash admission or grant a free allowance."""
    import sqlite3

    path = tmp_path / "ppma.sqlite"

    async def scenario() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "old", amount=60)
            # Model a row written while an older schema allowed terminal NULL.
            connection = sqlite3.connect(path)
            try:
                connection.execute("PRAGMA ignore_check_constraints = ON")
                connection.execute(
                    "UPDATE budget_reservations SET status = ?, actual = NULL WHERE attempt_id = ?",
                    (legacy_status, "old"),
                )
                connection.commit()
            finally:
                connection.close()
            # Failing closed means the unverified historical charge still
            # occupies its original 60 micro-USD reservation.
            await _reserve(ledger, "next", amount=40)
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "over", amount=1)
            reported = await ledger.daily("s1", at=NOW)
            assert reported is not None
            assert (reported.unknown, reported.pending, reported.settled, reported.available) == (
                60,
                40,
                0,
                0,
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("legacy_status", "legacy_actual", "charged"),
    [
        ("unsent", 25, 60),
        ("pending", 5, 60),
        ("unknown", 5, 60),
        ("unsent", 125, 125),
        ("pending", 125, 125),
        ("unknown", 125, 125),
        ("settled", None, 60),
        ("settled", -5, 60),
    ],
)
def test_legacy_inconsistent_rows_report_same_liability_as_admission(
    tmp_path: Path, legacy_status: str, legacy_actual: int | None, charged: int
) -> None:
    """Corrupt rows never undercount the reserved or already-reported liability."""
    import sqlite3

    path = tmp_path / "ppma.sqlite"

    async def scenario() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "old", amount=60)
            connection = sqlite3.connect(path)
            try:
                connection.execute("PRAGMA ignore_check_constraints = ON")
                connection.execute(
                    "UPDATE budget_reservations SET status = ?, actual = ? WHERE attempt_id = ?",
                    (legacy_status, legacy_actual, "old"),
                )
                connection.commit()
            finally:
                connection.close()
            # Neither a corrupt refund nor an unfinalized overage can lower
            # charge below max(original reservation, recorded actual).
            pending = max(0, 100 - charged)
            if pending:
                await _reserve(ledger, "next", amount=pending)
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "over", amount=1)
            for balance in (await ledger.daily("s1", at=NOW), await ledger.dispatch("d1")):
                assert balance is not None
                assert (balance.unknown, balance.pending, balance.settled, balance.available) == (
                    charged,
                    pending,
                    0,
                    0,
                )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("reserved", "actual", "status"),
    [
        (-5, -5, "settled"),
        (-5, 0, "unsent"),
        (0, None, "pending"),
        (-5, 125, "unknown"),
    ],
)
def test_corrupt_nonpositive_reservation_fails_closed(
    tmp_path: Path, reserved: int, actual: int | None, status: str
) -> None:
    """Malformed legacy reservation never becomes a refund or negative charge."""
    import sqlite3

    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "old", amount=60)
            connection = sqlite3.connect(path)
            try:
                connection.execute("PRAGMA ignore_check_constraints = ON")
                connection.execute(
                    "UPDATE budget_reservations SET reserved=?, actual=?, status=? "
                    "WHERE attempt_id='old'",
                    (reserved, actual, status),
                )
                connection.commit()
            finally:
                connection.close()
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "new", dispatch="d2", amount=1)
            for balance in (await ledger.daily("s1", at=NOW), await ledger.dispatch("d1")):
                assert balance is not None
                assert balance.unknown == MAX_MICRO_USD
                assert balance.available == 0

    asyncio.run(scenario())


def test_known_zero_cost_egress_settles_without_claiming_unsent(tmp_path: Path) -> None:
    """A free provider response was sent; it must not be mislabeled as never sent."""
    path = tmp_path / "ppma.sqlite"

    async def seed() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "free", amount=75)
            completed = await ledger.settle("free", actual=0)
            assert (completed.status, completed.actual, completed.reserved) == ("settled", 0, 75)
            assert await ledger.settle("free", actual=0) == completed
            with pytest.raises(MonetaryBudgetConflict):
                await ledger.release_unsent("free")
            with pytest.raises(MonetaryBudgetConflict):
                await ledger.settle("free", actual=1)

    async def reopen() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            recorded = await ledger.get("free")
            assert recorded is not None
            assert (recorded.status, recorded.actual) == ("settled", 0)
            remaining = await ledger.daily("s1", at=NOW)
            assert remaining is not None
            assert (remaining.pending, remaining.settled, remaining.available) == (0, 0, 100)
            # A zero-price completed call releases its reserved allowance, but
            # cannot be replayed or converted into an "unsent" proof.
            await _reserve(ledger, "next", dispatch="d2", amount=100)

    asyncio.run(seed())
    asyncio.run(reopen())


def test_unknown_egress_can_be_reconciled_as_verified_zero_cost() -> None:
    """Unknown must retain liability until a provider proves the call was free."""

    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            await _reserve(ledger, "a", amount=100)
            await ledger.mark_unknown("a")
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "b", dispatch="d2", amount=1)
            proof = await ledger.settle("a", actual=0)
            assert (proof.status, proof.actual) == ("settled", 0)
            with pytest.raises(MonetaryBudgetConflict):
                await ledger.release_unsent("a")
            available = await ledger.daily("s1", at=NOW)
            assert available is not None
            assert available.available == 100

    asyncio.run(scenario())


def test_cancellation_unknown_retains_liability_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "ppma.sqlite"

    async def seed() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            await _reserve(ledger, "a", amount=100)
            await ledger.mark_unknown("a")
            with pytest.raises(MonetaryBudgetConflict):
                await ledger.release_unsent("a")

    async def reopen() -> None:
        async with SqliteMonetaryBudget(path) as ledger:
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert (balance.unknown, balance.available) == (100, 0)
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "b", dispatch="d2", amount=1)
            assert (await ledger.settle("a", actual=30)).status == "settled"
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert balance.available == 70

    asyncio.run(seed())
    asyncio.run(reopen())


def test_reject_conflicting_dispatch_owner_or_limits_without_mutation() -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            await _reserve(ledger, "a")
            with pytest.raises(MonetaryBudgetConflict):
                await _reserve(ledger, "b", space="s2", dispatch="d1")
            with pytest.raises(MonetaryBudgetConflict):
                await _reserve(ledger, "b", daily=200)
            with pytest.raises(MonetaryBudgetConflict):
                await _reserve(ledger, "b", limit=200)
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert balance.pending == 60

    asyncio.run(scenario())


def test_utc_midnight_charges_original_day() -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            await _reserve(ledger, "a")
            await ledger.settle("a", actual=35)
            day2 = NOW + timedelta(minutes=2)
            await _reserve(ledger, "b", dispatch="d2", at=day2, amount=100)
            first = await ledger.daily("s1", at=NOW)
            second = await ledger.daily("s1", at=day2)
            assert first is not None
            assert (first.settled, first.available) == (35, 65)
            assert second is not None
            assert (second.pending, second.available) == (100, 0)

    asyncio.run(scenario())


def test_overage_is_recorded_and_further_admission_blocked() -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            await _reserve(ledger, "a", amount=80)
            await ledger.settle("a", actual=130)  # Provider exceeded predicted ceiling.
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert (balance.settled, balance.available) == (130, 0)
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "b", dispatch="d2", amount=1)

    asyncio.run(scenario())


def test_settled_overages_beyond_sqlite_int64_sum_stay_queryable() -> None:
    """Multiple huge reconciled overages must fail closed, not raise SQLite overflow."""

    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            for attempt in ("a", "b"):
                await _reserve(
                    ledger,
                    attempt,
                    amount=1,
                    daily=MAX_MICRO_USD,
                    limit=MAX_MICRO_USD,
                )
            for attempt in ("a", "b"):
                await ledger.settle(attempt, actual=MAX_MICRO_USD)
            daily = await ledger.daily("s1", at=NOW)
            dispatch = await ledger.dispatch("d1")
            assert daily is not None
            assert dispatch is not None
            assert daily.settled == 2 * MAX_MICRO_USD
            assert dispatch.settled == 2 * MAX_MICRO_USD
            assert daily.available == 0
            assert dispatch.available == 0
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(ledger, "c", amount=1, daily=MAX_MICRO_USD, limit=MAX_MICRO_USD)

    asyncio.run(scenario())


def test_spaces_isolated_and_zero_charge_proof() -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            await _reserve(ledger, "a", amount=100)
            await _reserve(ledger, "b", space="s2", dispatch="d2", amount=100)
            assert (await ledger.release_unsent("a")).actual == 0
            assert (await ledger.release_unsent("a")).status == "unsent"
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert balance.available == 100
            balance = await ledger.daily("s2", at=NOW)
            assert balance is not None
            assert balance.available == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("amount", [0, -1, 1.3, True, (1 << 63)])
def test_invalid_amounts_fail_before_a_write(amount: object) -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            with pytest.raises(ValueError, match="budget amounts"):
                await _reserve(ledger, "a", amount=amount)  # type: ignore[arg-type]
            assert await ledger.daily("s1", at=NOW) is None

    asyncio.run(scenario())


def test_naive_datetime_fails_closed() -> None:
    async def scenario() -> None:
        async with SqliteMonetaryBudget() as ledger:
            with pytest.raises(ValueError, match="storage timestamps"):
                await _reserve(ledger, "a", at=datetime(2026, 10, 18))
            assert await ledger.dispatch("d1") is None

    asyncio.run(scenario())


def test_cross_process_or_thread_sqlite_lock_serializes(tmp_path: Path) -> None:
    """Two independent database connections cannot both admit against stale totals."""

    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path) as a, SqliteMonetaryBudget(path) as b:
            await _reserve(a, "first", amount=40)
            results = await asyncio.gather(
                _reserve(a, "second", amount=60),
                _reserve(b, "third", amount=60),
                return_exceptions=True,
            )
            assert sum(isinstance(item, MonetaryBudgetExhausted) for item in results) == 1
            balance = await b.daily("s1", at=NOW)
            assert balance is not None
            assert balance.pending == 100

    asyncio.run(scenario())


@pytest.mark.parametrize("attempts", [("a", "b"), tuple("abcdefgh")])
def test_independent_os_processes_cannot_double_reserve(
    tmp_path: Path, attempts: tuple[str, ...]
) -> None:
    """Two interpreters race the same SQLite budget without pickling test functions."""
    import subprocess
    import sys

    path = str(tmp_path / "ppma.sqlite")
    script = """
import asyncio
import sys
from datetime import UTC, datetime
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget, MonetaryBudgetExhausted
async def main():
    async with SqliteMonetaryBudget(sys.argv[1]) as ledger:
        try:
            await ledger.reserve('s1', 'd1', sys.argv[2], at=datetime(2026, 10, 18, 23, 59,
                tzinfo=UTC), daily_ceiling=100, dispatch_ceiling=100, amount=70)
        except MonetaryBudgetExhausted:
            print('refused')
        else:
            print('admitted')
asyncio.run(main())
"""
    children = [
        subprocess.Popen(
            [sys.executable, "-c", script, path, attempt],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for attempt in attempts
    ]
    outputs = [child.communicate(timeout=20) for child in children]
    assert all(child.returncode == 0 for child in children), outputs
    assert sorted(stdout.strip() for stdout, _ in outputs) == ["admitted"] + ["refused"] * (
        len(attempts) - 1
    )


def test_sqlite_lock_cancellation_does_not_drop_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling a blocked awaiting task cannot roll back committed egress liability."""
    import sqlite3
    import threading

    original = SqliteMonetaryBudget._sync_reserve
    entered = threading.Event()
    finished = threading.Event()

    def synchronized_reserve(conn: sqlite3.Connection, *args: Any) -> MoneyReservation:
        entered.set()
        try:
            return original(conn, *args)
        finally:
            finished.set()

    monkeypatch.setattr(SqliteMonetaryBudget, "_sync_reserve", staticmethod(synchronized_reserve))

    async def scenario() -> None:
        path = tmp_path / "ppma.sqlite"
        async with SqliteMonetaryBudget(path, busy_timeout=3.0) as ledger:
            holder = sqlite3.connect(path, isolation_level=None)
            holder.execute("BEGIN IMMEDIATE")
            pending = asyncio.create_task(_reserve(ledger, "a", amount=90))
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait), timeout=2)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            holder.execute("COMMIT")
            holder.close()
            assert await asyncio.wait_for(asyncio.to_thread(finished.wait), timeout=5)
        async with SqliteMonetaryBudget(path) as recovered:
            attempt = await recovered.get("a")
            assert attempt is not None
            assert attempt.status == "pending"
            balance = await recovered.daily("s1", at=NOW)
            assert balance is not None
            assert balance.available == 10

    asyncio.run(scenario())


def test_connection_with_sqlite_row_factory_admits_existing_limits(tmp_path: Path) -> None:
    """Injected SQLite Row must compare ceiling values, not row objects against tuples."""
    import sqlite3

    path = str(tmp_path / "ppma.sqlite")
    connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    connection.row_factory = sqlite3.Row

    async def scenario() -> None:
        async with SqliteMonetaryBudget(connection=connection) as ledger:
            first = await _reserve(ledger, "a", amount=30)
            assert first.status == "pending"
            second = await _reserve(ledger, "b", amount=30)
            assert second.status == "pending"
            balance = await ledger.daily("s1", at=NOW)
            assert balance is not None
            assert balance.pending == 60

    try:
        asyncio.run(scenario())
    finally:
        connection.close()


def test_sqlite_implicit_rollback_preserves_original_error(tmp_path: Path) -> None:
    """SQLite auto-rollback on disk failure must not mask the primary exception."""
    import sqlite3

    class AutoAbortConnection(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
            if sql.startswith("INSERT INTO budget_reservations"):
                super().execute("ROLLBACK")
                raise sqlite3.OperationalError("simulated SQLITE_FULL")
            return super().execute(sql, parameters)

    connection = sqlite3.connect(
        str(tmp_path / "ppma.sqlite"),
        factory=AutoAbortConnection,
        check_same_thread=False,
        isolation_level=None,
    )

    async def scenario() -> None:
        async with SqliteMonetaryBudget(connection=connection) as ledger:
            with pytest.raises(sqlite3.OperationalError, match="simulated SQLITE_FULL"):
                await _reserve(ledger, "a")
            assert await ledger.get("a") is None
            assert await ledger.daily("s1", at=NOW) is None

    try:
        asyncio.run(scenario())
    finally:
        connection.close()


def test_revision_does_not_change_on_idempotent_or_refused_admission(tmp_path: Path) -> None:
    """An uncommitted/refused request does not cause spurious periodic backups."""
    import sqlite3

    path = tmp_path / "ppma.sqlite"

    async def scenario() -> None:
        async with SqliteMonetaryBudget(path) as budget:
            first = await _reserve(budget, "a")
            with closing(sqlite3.connect(path)) as reader:
                initial = reader.execute(
                    "SELECT revision FROM budget_revision WHERE id = 1"
                ).fetchone()
                assert initial is not None
                assert initial[0] == 3
            assert await _reserve(budget, "a") == first
            with pytest.raises(MonetaryBudgetExhausted):
                await _reserve(budget, "rejected", amount=101)
            with closing(sqlite3.connect(path)) as reader:
                unchanged = reader.execute(
                    "SELECT revision FROM budget_revision WHERE id = 1"
                ).fetchone()
                assert unchanged == initial
            await budget.mark_unknown("a")
            with closing(sqlite3.connect(path)) as reader:
                changed = reader.execute(
                    "SELECT revision FROM budget_revision WHERE id = 1"
                ).fetchone()
                assert changed is not None
                assert changed[0] == initial[0] + 1

    asyncio.run(scenario())


def test_revision_setup_failure_closes_owned_connection_but_not_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F11: rejected revision migration cannot leak owned SQLite handles."""
    import sqlite3

    path = tmp_path / "budget.sqlite"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE budget_revision (id INTEGER PRIMARY KEY)")
        connection.commit()

    original = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def tracked_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = cast(sqlite3.Connection, original(*args, **kwargs))
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    with pytest.raises(ValueError, match="incompatible budget_revision schema"):
        SqliteMonetaryBudget(path)
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        opened[0].execute("SELECT 1")

    external = original(path, check_same_thread=False, isolation_level=None)
    try:
        with pytest.raises(ValueError, match="incompatible budget_revision schema"):
            SqliteMonetaryBudget(connection=external)
        assert external.execute("SELECT 1").fetchone() == (1,)
    finally:
        external.close()


def test_savepoint_begin_failure_closes_owned_budget_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F12: the initial SAVEPOINT failure must not leak the owned SQLite handle."""
    import sqlite3

    original = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def deny_begin(
        action: int,
        operation: str | None,
        _name: str | None,
        _database: str | None,
        _source: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_SAVEPOINT and operation == "BEGIN":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def tracked_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = cast(sqlite3.Connection, original(*args, **kwargs))
        connection.set_authorizer(deny_begin)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        SqliteMonetaryBudget(tmp_path / "savepoint_denied.sqlite")
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        opened[0].execute("SELECT 1")


def test_rollback_failure_keeps_original_migration_error_on_injected_connection(
    tmp_path: Path,
) -> None:
    """F13: failed cleanup cannot obscure schema rejection or close an injected handle."""
    import sqlite3

    path = tmp_path / "incompatible.sqlite"
    with closing(sqlite3.connect(path)) as setup:
        setup.execute("CREATE TABLE budget_revision (id INTEGER PRIMARY KEY)")
        setup.commit()

    connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)

    def deny_rollback(
        action: int,
        operation: str | None,
        _name: str | None,
        _database: str | None,
        _source: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_SAVEPOINT and operation == "ROLLBACK":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_rollback)
    try:
        with pytest.raises(ValueError, match="incompatible budget_revision schema"):
            SqliteMonetaryBudget(connection=connection)
        assert connection.execute("SELECT 1").fetchone() == (1,)
    finally:
        connection.close()
