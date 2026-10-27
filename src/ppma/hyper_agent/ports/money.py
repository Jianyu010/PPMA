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

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

MICRO_USD = 1_000_000
"""Micromoney per US dollar, the ledger's unit (the Core's ceilings are floats, this is not)."""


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


@dataclass(frozen=True, slots=True)
class MoneyPolicy:
    """The owner's monetary admission: the ceilings every dispatch runs under (#157 B2/B4).

    ``daily_ceiling_micro_usd`` is the Space/day ceiling and ``attempt_ceiling_micro_usd`` the
    most one physical attempt may be reserved for; the ledger holds both, so a dispatch cannot
    spend past the day and a retry cannot silently double its own. A deployment that configures
    no policy admits nothing: an ask then carries no terms, and a live adapter's unverified-cap
    refusal (B3) still stands.
    """

    daily_ceiling_micro_usd: int
    attempt_ceiling_micro_usd: int

    def __post_init__(self) -> None:
        for name in ("daily_ceiling_micro_usd", "attempt_ceiling_micro_usd"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"MoneyPolicy.{name} must be a positive integer of micro-USD")
        if self.attempt_ceiling_micro_usd > self.daily_ceiling_micro_usd:
            raise ValueError(
                "MoneyPolicy.attempt_ceiling_micro_usd cannot exceed the day's: one attempt "
                "could never be admitted"
            )

    def terms(
        self, *, space: str, dispatch_id: str, dispatch_ceiling_usd: float | None
    ) -> MoneyTerms | None:
        """The terms one dispatch is admitted under, or ``None`` when it cannot be admitted.

        ``dispatch_ceiling_usd`` is the Core's own cap for the dispatch (``Budget.max_cost_usd``).
        A dispatch that names none is bounded by the day alone, which is what "no dispatch
        ceiling" means. A cap that cannot be read as money — not finite, not positive — admits
        nothing: unreservable money fails closed here exactly as it does in the ledger.
        """
        if not space.strip() or not dispatch_id.strip():
            return None
        ceiling = (
            self.daily_ceiling_micro_usd
            if dispatch_ceiling_usd is None
            else _micro_usd(dispatch_ceiling_usd)
        )
        if ceiling is None or ceiling <= 0:
            return None
        return MoneyTerms(
            space=space,
            dispatch_id=dispatch_id,
            daily_ceiling_micro_usd=self.daily_ceiling_micro_usd,
            dispatch_ceiling_micro_usd=ceiling,
            attempt_prefix=f"{space}:{dispatch_id}",
        )


def _micro_usd(usd: float) -> int | None:
    """``usd`` in micro-USD, or ``None`` when it is not a finite, nonnegative amount."""
    if not math.isfinite(usd) or usd < 0:
        return None
    return round(usd * MICRO_USD)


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


__all__ = ["MICRO_USD", "MonetaryLedger", "MoneyPolicy", "MoneyTerms"]
