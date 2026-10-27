"""The Stage-A SQLite ledger as HyperAgent's monetary port (#157 B2).

``SqliteMonetaryBudget`` speaks storage's vocabulary and HyperAgent refuses in its own
(``BudgetExhaustedError`` for funds, ``UnverifiableBudgetError`` for a ledger that cannot decide).
This bridge is the one place the two meet, so neither component learns the other's errors: the
storage adapter stays usable on its own, and the engine edge stays ignorant of SQLite.

Failing closed is the rule. Only an exhausted ceiling becomes ``BudgetExhaustedError`` — the Core
decides what to do about money. Anything else the ledger raises (a conflict, a closed store, a
busy database) means admission could not be *decided*, so the attempt is refused with
``UnverifiableBudgetError`` and nothing is sent. Both carry ``calls = 0``.
"""

from __future__ import annotations

from datetime import datetime

from ppma.hyper_agent.ports.errors import BudgetExhaustedError, UnverifiableBudgetError
from ppma.hyper_agent.ports.money import MoneyTerms
from ppma.storage.adapters.monetary_budget import (
    MonetaryBudgetExhausted,
    SqliteMonetaryBudget,
)

EXHAUSTED = "S2 dispatch or Space/day cost budget exhausted"
"""What the Core is told when the ceilings, not the ledger, refused the attempt."""

UNDECIDED = "the cost ledger could not admit this attempt; nothing was sent"
"""What the Core is told when admission could not be decided — never a top-up prompt."""


class LedgerMonetary:
    """A ``MonetaryLedger`` over the durable SQLite reservations of one PPMA store."""

    def __init__(self, ledger: SqliteMonetaryBudget) -> None:
        self._ledger = ledger

    async def reserve(
        self, terms: MoneyTerms, attempt_id: str, *, at: datetime, amount_micro_usd: int
    ) -> None:
        """Reserve under both ceilings; an undecided admission refuses with nothing written."""
        try:
            await self._ledger.reserve(
                terms.space,
                terms.dispatch_id,
                attempt_id,
                at=at,
                daily_ceiling=terms.daily_ceiling_micro_usd,
                dispatch_ceiling=terms.dispatch_ceiling_micro_usd,
                amount=amount_micro_usd,
            )
        except MonetaryBudgetExhausted as exc:
            raise BudgetExhaustedError(EXHAUSTED) from exc
        except Exception as exc:
            # Fail closed: a ledger that cannot decide must never let a paid call through.
            raise UnverifiableBudgetError(UNDECIDED) from exc

    async def settle(self, attempt_id: str, *, actual_micro_usd: int) -> None:
        """Settle the provider's reported cost, a confirmed zero included."""
        await self._ledger.settle(attempt_id, actual=actual_micro_usd)

    async def mark_unknown(self, attempt_id: str) -> None:
        """Keep the reservation: the attempt may have been sent and was not measured."""
        await self._ledger.mark_unknown(attempt_id)

    async def release_unsent(self, attempt_id: str) -> None:
        """Release a proven unsent attempt."""
        await self._ledger.release_unsent(attempt_id)


__all__ = ["EXHAUSTED", "UNDECIDED", "LedgerMonetary"]
