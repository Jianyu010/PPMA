"""S2 monetary admission: what one paid attempt is reserved under, and the ledger that holds it.

HyperAgent never prices an attempt. The Core decides money (ADR-0028 §5): it names the Space, the
Dispatch's ceiling and the day's ceiling, and this module is the contract that carries them to the
engine edge, where :class:`~ppma.hyper_agent.adapters.agents.money.MoneyAgent` reserves an attempt
before it is sent and settles it afterwards. A ledger holds those reservations durably, so a
liability survives cancellation, restart and crash (#157).

Two rules shape the vocabulary:

* A refusal to admit is ``BudgetExhaustedError`` with ``calls = 0`` — nothing was sent, and the
  Core decides what to do. A ledger that cannot decide is ``UnverifiableBudgetError`` with
  ``calls = 0``: an unreadable ledger fails closed rather than letting a paid call through.
* An attempt whose egress is uncertain keeps its full reservation. Only a proven unsent attempt is
  released, and a sent call that reported a known cost is settled with that cost — a confirmed
  zero included, which is not the same fact as unsent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class MoneyTerms:
    """The durable identity and ceilings one ask's paid attempts are admitted under (#157 B2).

    ``space`` and ``dispatch_id`` are the ledger's keys, not display names: the Core copies them
    from the Dispatch it is running. Ceilings are integer micro-USD, never floats.
    ``attempt_prefix`` begins every attempt id this ask reserves, so an owner reading the ledger
    can trace a charge back to its Dispatch; the attempt's own suffix makes it unique.
    """

    space: str
    dispatch_id: str
    daily_ceiling_micro_usd: int
    dispatch_ceiling_micro_usd: int
    attempt_prefix: str

    def __post_init__(self) -> None:
        for name in ("space", "dispatch_id", "attempt_prefix"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"MoneyTerms.{name} must not be empty")
        for name in ("daily_ceiling_micro_usd", "dispatch_ceiling_micro_usd"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"MoneyTerms.{name} must be nonnegative integer micro-USD")


class MonetaryLedger(Protocol):
    """Durable reservations for one Dispatch under its Space/day and Dispatch ceilings.

    Implementations must be atomic per call: a ``reserve`` either holds the whole amount under
    both ceilings or refuses with nothing written. ``settle``, ``mark_unknown`` and
    ``release_unsent`` are idempotent for the same terminal fact and may not change one into
    another. The HyperAgent failure vocabulary is the contract's, not the implementer's: the
    adapter that bridges a store translates its own errors into ``BudgetExhaustedError`` (funds)
    or ``UnverifiableBudgetError`` (cannot decide), both with ``calls = 0``.
    """

    async def reserve(
        self,
        terms: MoneyTerms,
        attempt_id: str,
        *,
        at: datetime,
        amount_micro_usd: int,
    ) -> None:
        """Atomically hold ``amount_micro_usd`` for ``attempt_id``, or refuse and hold nothing."""
        ...

    async def settle(self, attempt_id: str, *, actual_micro_usd: int) -> None:
        """Replace a reservation with the provider's reported cost of the attempt (zero allowed)."""
        ...

    async def mark_unknown(self, attempt_id: str) -> None:
        """Keep the reservation: the attempt may have been sent and its cost is not known."""
        ...

    async def release_unsent(self, attempt_id: str) -> None:
        """Release the reservation: the attempt provably reached no provider."""
        ...


__all__ = ["MonetaryLedger", "MoneyTerms"]
