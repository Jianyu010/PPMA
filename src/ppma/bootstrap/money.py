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

import math
from collections.abc import Mapping
from datetime import datetime

from ppma.hyper_agent.ports.errors import BudgetExhaustedError, UnverifiableBudgetError
from ppma.hyper_agent.ports.money import MICRO_USD, MoneyPolicy, MoneyTerms
from ppma.storage.adapters.monetary_budget import (
    MonetaryBudgetExhausted,
    SqliteMonetaryBudget,
)

DAILY_ENV = "PPMA_MONEY_DAILY_CEILING_USD"
"""The Space/day ceiling, in US dollars: the most one Space may spend in one UTC day."""

ATTEMPT_ENV = "PPMA_MONEY_ATTEMPT_CEILING_USD"
"""The most one physical S2 attempt is reserved for, in US dollars."""


def money_policy(environ: Mapping[str, str]) -> MoneyPolicy | None:
    """The owner's S2 admission policy, or ``None`` when this deployment configured none.

    Both ceilings are opt-in together: setting one alone is a configuration error, since a day
    ceiling without an attempt ceiling cannot reserve an attempt and an attempt ceiling without a
    day ceiling bounds nothing across a day. An unconfigured deployment admits nothing, so a
    money-capped live ask is still refused before egress rather than sent unreserved (B3).
    """
    daily = environ.get(DAILY_ENV, "").strip()
    attempt = environ.get(ATTEMPT_ENV, "").strip()
    if not daily and not attempt:
        return None
    if not daily or not attempt:
        raise ValueError(f"{DAILY_ENV} and {ATTEMPT_ENV} must be set together")
    return MoneyPolicy(
        daily_ceiling_micro_usd=_micro_usd(daily, DAILY_ENV),
        attempt_ceiling_micro_usd=_micro_usd(attempt, ATTEMPT_ENV),
    )


def _micro_usd(raw: str, name: str) -> int:
    """``raw`` US dollars as integer micro-USD; a malformed or nonpositive value fails the build."""
    try:
        usd = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number of US dollars, got {raw!r}") from exc
    if not math.isfinite(usd) or usd <= 0:
        raise ValueError(f"{name} must be a positive number of US dollars, got {raw!r}")
    return round(usd * MICRO_USD)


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


__all__ = [
    "ATTEMPT_ENV",
    "DAILY_ENV",
    "EXHAUSTED",
    "UNDECIDED",
    "LedgerMonetary",
    "money_policy",
]
