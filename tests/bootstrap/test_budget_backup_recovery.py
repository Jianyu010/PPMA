"""#157 B4: real PPMA backup/restore must retain S2 budget obligations.

This checks the storage/backup seam, not live per-provider monetary admission.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.backups import backup_once, restore_into
from ppma.storage.adapters.monetary_budget import (
    MonetaryBudgetConflict,
    MonetaryBudgetExhausted,
    SqliteMonetaryBudget,
)

AT = datetime(2026, 10, 21, 0, 0, tzinfo=UTC)


async def _reserve(ledger: SqliteMonetaryBudget, attempt: str, amount: int) -> None:
    await ledger.reserve(
        "owner-space",
        "dispatch-1",
        attempt,
        at=AT,
        daily_ceiling=100,
        dispatch_ceiling=100,
        amount=amount,
    )


@pytest.mark.anyio
async def test_real_backup_restore_keeps_unknown_pending_and_settled_costs(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    backups = tmp_path / "backups"
    restored = tmp_path / "restored"

    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        # Use the actual PPMA database rather than a separate budget-only fixture.
        async with SqliteMonetaryBudget(data / "ppma.sqlite") as ledger:
            await _reserve(ledger, "sent-unknown", 60)
            await ledger.mark_unknown("sent-unknown")
            await _reserve(ledger, "crash-pending", 20)
            await _reserve(ledger, "verified-cost", 10)
            await ledger.settle("verified-cost", actual=10)
            await _reserve(ledger, "never-sent", 10)
            await ledger.release_unsent("never-sent")
            balance = await ledger.daily("owner-space", at=AT)
            assert balance is not None
            assert (balance.unknown, balance.pending, balance.settled, balance.available) == (
                60,
                20,
                10,
                10,
            )
            # Online backup while a budget connection and PPMA runtime exist.
            assert backup_once(backups, data).outcome == "ok"

    assert restore_into(backups, restored).outcome == "ok"
    async with SqliteMonetaryBudget(restored / "ppma.sqlite") as ledger:
        assert (await ledger.get("sent-unknown")).status == "unknown"  # type: ignore[union-attr]
        assert (await ledger.get("crash-pending")).status == "pending"  # type: ignore[union-attr]
        assert (await ledger.get("verified-cost")).actual == 10  # type: ignore[union-attr]
        assert (await ledger.get("never-sent")).status == "unsent"  # type: ignore[union-attr]
        for balance in (
            await ledger.daily("owner-space", at=AT),
            await ledger.dispatch("dispatch-1"),
        ):
            assert balance is not None
            assert (balance.unknown, balance.pending, balance.settled, balance.available) == (
                60,
                20,
                10,
                10,
            )
        # A duplicated attempt after restore is idempotent and does not double-charge.
        await _reserve(ledger, "crash-pending", 20)
        with pytest.raises(MonetaryBudgetExhausted):
            await _reserve(ledger, "too-expensive", 11)
        # An uncertain outbound call can never turn into an unsent refund.
        with pytest.raises(MonetaryBudgetConflict):
            await ledger.release_unsent("sent-unknown")
        await _reserve(ledger, "remaining", 10)
        balance = await ledger.daily("owner-space", at=AT)
        assert balance is not None
        assert balance.available == 0
