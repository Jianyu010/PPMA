"""``MoneyAgent``: a durable S2 monetary reservation around every paid attempt (#157 B2, #2122).

Sits at the engine edge, under the call policy, so each *physical* attempt is admitted before it
is sent — a retry is another attempt and reserves again. The Core's ask rides its terms on
``AskRequest.money``; an ask without them (System-1, replay, fake, uncapped) passes through and
reserves nothing.

The reservation is an attempt's declared ceiling multiplied by the calls it may make. The upper
bound is ``REASK_RESERVE = 2``: one admitted attempt may make one shape re-ask inside the adapter
(spec §15), and the same conservative bound is what ``CallCap`` counts against. When the ask
provably cannot make a second call — text or ``OptionsShape``, or through an adapter that makes
only one provider call — the reservation is tuned down to ``1 * ceiling`` (#2122). The invariant
``1 <= reserve <= CallCap`` holds across both shapes and caps. While a reservation is pending a
concurrent ask can be refused even though the finished attempt proves cheaper; that is the price
of reserving before egress rather than after.

Settlement follows what is actually known. A reported cost — an explicit zero included — settles
the attempt with it. An attempt that failed with ``calls = 0`` (a preflight refusal, a replay miss)
is proven unsent and released. Anything else — a failure after some calls, an unknown cost, a
cancellation — keeps its full reservation, because egress that was not measured cannot be
refunded. A ledger failure while reserving refuses the ask (nothing was sent); a ledger failure
while settling is logged and the answer is still returned, because the money is spent either way
and a reservation left pending is the fail-safe side for the next admission.

This adapter adds no retry loop of its own: a refused attempt is a permanent
``BudgetExhaustedError``, which the call policy above it does not retry.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import uuid4

from ppma.hyper_agent.adapters.agents.tally import CallCap
from ppma.hyper_agent.adapters.replay.cassette import ReplayMiss
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, JsonShape
from ppma.hyper_agent.ports.errors import InferenceError
from ppma.hyper_agent.ports.money import MonetaryLedger, MoneyTerms

_log = logging.getLogger(__name__)

REASK_RESERVE = 2
"""Maximum calls one admitted attempt may make: the attempt and its one shape re-ask (spec §15).

This is the upper bound across all shapes and adapters, and the fallback when an engine cannot be
classified. Per-ask reservation tunes down from this maximum: asks without a ``JsonShape`` or on
adapters that issue only one provider call reserve only 1 x ceiling (#2122).
"""

MICRO_USD = 1_000_000
"""Micromoney per US dollar, the ledger's unit."""


def _detect_max_calls_per_attempt(agent: Agent) -> int:
    """Find the engine's declared call capability, or default to ``REASK_RESERVE``."""
    visited: set[int] = set()
    current: Any = agent
    while current is not None:
        if id(current) in visited:
            break
        visited.add(id(current))
        if hasattr(current, "max_calls_per_attempt"):
            return int(current.max_calls_per_attempt)
        current = getattr(current, "_inner", None)
    return REASK_RESERVE


def _find_cap(agent: Agent) -> CallCap | None:
    """Find any enclosing ``CallCap`` on the agent chain."""
    visited: set[int] = set()
    current: Any = agent
    while current is not None:
        if id(current) in visited:
            break
        visited.add(id(current))
        if hasattr(current, "_cap") and isinstance(current._cap, CallCap):
            return current._cap
        current = getattr(current, "_inner", None)
    return None


class MoneyAgent:
    """An agent whose every paid attempt is reserved against the S2 ledger before it is sent."""

    def __init__(
        self,
        inner: Agent,
        ledger: MonetaryLedger,
        *,
        attempt_ceiling_micro_usd: int,
        clock: Callable[[], datetime],
        max_calls_per_attempt: int | None = None,
        cap: CallCap | None = None,
    ) -> None:
        if attempt_ceiling_micro_usd <= 0:
            raise ValueError("MoneyAgent.attempt_ceiling_micro_usd must be positive")
        if max_calls_per_attempt is None:
            max_calls_per_attempt = _detect_max_calls_per_attempt(inner)
        if max_calls_per_attempt < 1:
            raise ValueError(
                f"MoneyAgent.max_calls_per_attempt must be >= 1, got {max_calls_per_attempt}"
            )
        if cap is None:
            cap = _find_cap(inner)
        if cap is not None and max_calls_per_attempt > cap.max_calls:
            raise ValueError(
                f"MoneyAgent.max_calls_per_attempt ({max_calls_per_attempt}) "
                f"exceeds CallCap ({cap.max_calls})"
            )
        self._inner = inner
        self._ledger = ledger
        self._ceiling = attempt_ceiling_micro_usd
        self._clock = clock
        self._max_calls_per_attempt = max_calls_per_attempt
        self._cap = cap

    @property
    def name(self) -> str:
        """The wrapped agent's id (provenance names the agent that answered)."""
        return self._inner.name

    def _reserve_calls(self, request: AskRequest) -> int:
        """Calls to reserve for this attempt based on adapter capability and request shape."""
        if isinstance(request.shape, JsonShape):
            return self._max_calls_per_attempt
        return 1

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Reserve the attempt, ask, then settle it by what is known about its egress."""
        terms = request.money
        if terms is None:
            return await self._inner.ask(request)
        attempt = f"{terms.attempt_prefix}:{uuid4().hex}"
        calls = self._reserve_calls(request)
        await self._reserve(terms, attempt, calls=calls)
        try:
            answer = await self._inner.ask(request)
        except ReplayMiss:
            await self._finish(self._ledger.release_unsent(attempt), attempt)
            raise
        except InferenceError as exc:
            if exc.calls > 0:
                await self._finish(self._ledger.mark_unknown(attempt), attempt)
            else:
                await self._finish(self._ledger.release_unsent(attempt), attempt)
            raise
        except BaseException:
            # Cancellation, or a failure this port does not classify: egress is uncertain, so the
            # reservation stays until a reconciliation proves otherwise.
            await self._finish(self._ledger.mark_unknown(attempt), attempt)
            raise
        settle = self._settlement(answer)
        if settle is None:
            await self._finish(self._ledger.mark_unknown(attempt), attempt)
        else:
            await self._finish(self._ledger.settle(attempt, actual_micro_usd=settle), attempt)
        return answer

    async def _reserve(self, terms: MoneyTerms, attempt: str, *, calls: int) -> None:
        """Hold the attempt's ceiling, or refuse the ask with nothing sent."""
        try:
            await self._ledger.reserve(
                terms, attempt, at=self._clock(), amount_micro_usd=self._ceiling * calls
            )
        except InferenceError as exc:
            # The ask is refused before any egress, whatever the ledger's default count says.
            exc.calls = 0
            raise

    @staticmethod
    def _settlement(answer: AskAnswer) -> int | None:
        """The answer's reported cost in micro-USD, or ``None`` when the engine reported none."""
        usage = answer.usage
        if not usage.cost_known:
            return None
        cost = usage.cost_usd
        if not math.isfinite(cost) or cost < 0:
            return None
        return round(cost * MICRO_USD)

    async def _finish(self, work: Awaitable[None], attempt: str) -> None:
        """Run one settlement step; a ledger failure is logged, never allowed to change the answer.

        A step that fails leaves the reservation pending — the conservative side, since the
        attempt may have been sent — and the next admission sees the retained liability.
        """
        try:
            await work
        except Exception as exc:
            _log.warning(
                "cost ledger could not finalize attempt %s (%s); its reservation stays held",
                attempt,
                type(exc).__name__,
            )
