"""MoneyAgent over the durable ledger, end to end: the admission cases #157 B4 names.

``tests/storage/adapters/test_monetary_budget.py`` proves the reservation store on its own and
``tests/hyper_agent/adapters/agents/test_money.py`` proves the agent's settlement rules against a
fake ledger. This module joins them — a real ``SqliteMonetaryBudget``, the ``LedgerMonetary``
bridge, and ``MoneyAgent`` — and measures the cases the B4 integration box lists that only appear
at that join: two paid asks racing for the last attempt, a retry paying for a second attempt, a
hot-swapped engine paying into the same ledger, an attempt whose settlement crosses UTC midnight,
and a provider overage that has to be recorded rather than absorbed.

Every engine here is a fake: no model call, no network (AGENTS.md §4 inv. 12).
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap.money import LedgerMonetary
from ppma.hyper_agent.adapters.agents.money import REASK_RESERVE, MoneyAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    JsonShape,
    ModelProvenance,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.money import MoneyTerms
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget

AT = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
LATE = datetime(2026, 10, 27, 23, 59, 59, tzinfo=UTC)
NEXT_DAY = datetime(2026, 10, 28, 0, 0, 1, tzinfo=UTC)

DAY = 1_000_000  # one dollar, in micro-USD
DISPATCH = 100_000  # ten cents
CEILING = 20_000  # two cents per attempt, so one attempt holds CEILING * REASK_RESERVE
HELD = CEILING * REASK_RESERVE  # what one admitted attempt reserves


def _terms(dispatch_ceiling: int = DISPATCH, *, daily_ceiling: int = DAY) -> MoneyTerms:
    return MoneyTerms(
        space="owner-space",
        dispatch_id="dispatch-1",
        daily_ceiling_micro_usd=daily_ceiling,
        dispatch_ceiling_micro_usd=dispatch_ceiling,
        attempt_prefix="dispatch-1",
    )


def _request(terms: MoneyTerms) -> AskRequest:
    return AskRequest(
        task="mission.run", instructions="i", question="q", shape=JsonShape({}), money=terms
    )


class _Engine:
    """An engine that answers with a reported cost, reports none, or fails ``failures`` times."""

    def __init__(
        self,
        cost_usd: float = 0.0,
        *,
        cost_known: bool = True,
        failures: int = 0,
        on_ask: Callable[[], None] | None = None,
    ) -> None:
        self._cost_usd = cost_usd
        self._cost_known = cost_known
        self._failures = failures
        self._on_ask = on_ask
        self.asked = 0

    @property
    def name(self) -> str:
        """The adapter id."""
        return "engine"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer, or raise a transient failure that counts the call it spent."""
        self.asked += 1
        if self._failures and self.asked <= self._failures:
            raise TransientInferenceError("the gateway answered 503")
        if self._on_ask is not None:
            # Runs between admission and settlement, which is the only window a test can use to
            # move the wall clock past the reservation's day (#2005 F1).
            self._on_ask()
        return AskAnswer(
            text="answer",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="engine", model=None, at=AT),
            usage=Usage(cost_usd=self._cost_usd, cost_known=self._cost_known),
        )


def _gate(
    engine: _Engine,
    store: SqliteMonetaryBudget,
    *,
    clock: Callable[[], datetime] | None = None,
) -> MoneyAgent:
    """One engine edge over the shared durable ledger, reading ``clock`` for admission time."""
    return MoneyAgent(
        engine,
        LedgerMonetary(store),
        attempt_ceiling_micro_usd=CEILING,
        clock=clock if clock is not None else lambda: AT,
    )


@pytest.mark.anyio
async def test_two_concurrent_asks_cannot_both_take_the_last_attempt(tmp_path: Path) -> None:
    """The dispatch ceiling is one attempt wide, so exactly one of two racing asks is admitted.

    Both asks reserve before either settles (the engine reports no cost, so the reservation is
    kept), which is the window B2 exists for: admission is decided against the durable row, not
    against what a finished attempt later proves it cost. The refused ask must carry ``calls = 0``,
    because a refusal that reported a call would be indistinguishable from egress that failed.
    """
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        engine = _Engine(cost_known=False)
        gate = _gate(engine, store)
        terms = _terms(dispatch_ceiling=HELD)
        results = await asyncio.gather(
            gate.ask(_request(terms)), gate.ask(_request(terms)), return_exceptions=True
        )
        answers = [result for result in results if isinstance(result, AskAnswer)]
        refusals = [result for result in results if isinstance(result, BaseException)]
        assert len(answers) == 1, "one attempt's money admits exactly one attempt"
        assert len(refusals) == 1
        # Either refusal is the fail-closed answer: an exhausted ceiling names itself, and a
        # ledger that could not decide refuses rather than guessing. Both keep `calls` at 0.
        assert isinstance(refusals[0], BudgetExhaustedError)
        assert refusals[0].calls == 0, "a refused attempt sent nothing"
        assert engine.asked == 1, "the refused ask never reached the engine"
        balance = await store.dispatch("dispatch-1")
        assert balance is not None
        assert balance.settled + balance.pending + balance.unknown == HELD


@pytest.mark.anyio
async def test_a_retry_pays_for_a_second_attempt_rather_than_reusing_the_first(
    tmp_path: Path,
) -> None:
    """A transient failure keeps its reservation, and the retry reserves again (#157 B2).

    The call policy retries a transient error, and a retry is another physical attempt: the first
    attempt's liability stays unknown because egress that was not measured cannot be refunded, and
    the second attempt holds its own money on top of it.
    """
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        engine = _Engine(0.004, failures=1)
        gate = _gate(engine, store)
        with pytest.raises(TransientInferenceError):
            await gate.ask(_request(_terms()))
        await gate.ask(_request(_terms()))
        assert engine.asked == 2
        balance = await store.dispatch("dispatch-1")
        assert balance is not None
        assert balance.unknown == HELD, "an unmeasured failed attempt keeps its money"
        assert balance.settled == 4_000, "the retry settled its own reported cost"


@pytest.mark.anyio
async def test_a_hot_swapped_engine_pays_into_the_ledger_it_did_not_open(tmp_path: Path) -> None:
    """Swapping the engine keeps the same ledger, so earlier spend still bounds the new one.

    A hot swap replaces the agent, not the money: the replacement's first attempt is admitted
    against what the previous engine already spent and holds, and the ceiling is neither raised
    nor reset by the swap.
    """
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        await _gate(_Engine(0.004), store).ask(_request(_terms()))
        replacement = _Engine(cost_known=False)
        gate = _gate(replacement, store)
        await gate.ask(_request(_terms()))
        await gate.ask(_request(_terms()))
        with pytest.raises(BudgetExhaustedError) as caught:
            await gate.ask(_request(_terms()))
        assert caught.value.calls == 0
        assert replacement.asked == 2
        balance = await store.dispatch("dispatch-1")
        assert balance is not None
        assert (balance.settled, balance.unknown) == (4_000, 2 * HELD)
        assert balance.settled + balance.pending + balance.unknown <= DISPATCH


@pytest.mark.anyio
async def test_an_attempt_admitted_before_midnight_is_billed_to_that_day(tmp_path: Path) -> None:
    """A settlement that happens after UTC midnight still belongs to the day of admission.

    The day is the admission day of the reservation, not the day the answer came back, so a slow
    attempt cannot be moved into a fresh day's ceiling — and the new day starts with its own, which
    is what makes yesterday's spend unable to block today's first ask.
    """
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        # The day is one attempt plus three cents: admitting the next day's attempt *and* carrying
        # yesterday's four-cent settlement would total 44_000 and be refused, so the second
        # admission below is what proves the spend was not inherited.
        tight = HELD + 3_000
        now = [LATE]
        # The engine flips the wall clock between admission and settlement, so the settlement
        # really does happen on the next day while the reservation was made on the previous one.
        await _gate(
            _Engine(0.004, on_ask=lambda: now.__setitem__(0, NEXT_DAY)),
            store,
            clock=lambda: now[0],
        ).ask(_request(_terms(daily_ceiling=tight)))
        yesterday = await store.daily("owner-space", at=LATE)
        assert yesterday is not None
        assert yesterday.settled == 4_000, "the late attempt stayed on its admission day"
        assert yesterday.available == tight - 4_000
        assert await store.daily("owner-space", at=NEXT_DAY) is None, (
            "a settlement never opens the next day's ledger"
        )
        await _gate(_Engine(0.004), store, clock=lambda: NEXT_DAY).ask(
            _request(_terms(daily_ceiling=tight))
        )
        today = await store.daily("owner-space", at=NEXT_DAY)
        assert today is not None
        assert today.settled == 4_000, "the new day admits against its own ceiling"
        assert today.available == tight - 4_000, "yesterday's spend is not carried forward"


@pytest.mark.anyio
async def test_a_provider_overage_is_recorded_and_stops_the_next_attempt(tmp_path: Path) -> None:
    """A reported cost above the attempt's reservation is recorded, never absorbed silently.

    The reservation is a conservative bound on one attempt, not a cap the provider honours; when
    the engine reports more than it held, the money is spent either way, so the ledger records the
    real cost and the next admission is refused against it.
    """
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        engine = _Engine(0.10)  # ten cents reported against a four-cent reservation
        gate = _gate(engine, store)
        await gate.ask(_request(_terms()))
        balance = await store.dispatch("dispatch-1")
        assert balance is not None
        assert balance.settled == 100_000, "the reported cost is what was recorded"
        assert balance.available == 0, "the overage is not given back as headroom"
        with pytest.raises(BudgetExhaustedError) as caught:
            await gate.ask(_request(_terms()))
        assert caught.value.calls == 0
        assert engine.asked == 1, "the refused attempt was never sent"
