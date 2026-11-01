"""The Stage-A ledger behind HyperAgent's monetary port, and the gate over it (#157 B2)."""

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
    UnverifiableBudgetError,
    Usage,
)
from ppma.hyper_agent.ports.money import MoneyTerms
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget

AT = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
DAY = 1_000_000  # one dollar, in micro-USD
DISPATCH = 100_000  # ten cents
CEILING = 20_000  # two cents per attempt


def _terms(dispatch_ceiling: int = DISPATCH) -> MoneyTerms:
    return MoneyTerms(
        space="owner-space",
        dispatch_id="dispatch-1",
        daily_ceiling_micro_usd=DAY,
        dispatch_ceiling_micro_usd=dispatch_ceiling,
        attempt_prefix="dispatch-1",
    )


def _request(terms: MoneyTerms) -> AskRequest:
    return AskRequest(
        task="mission.run", instructions="i", question="q", shape=JsonShape({}), money=terms
    )


class _Answering:
    """An engine that answers with a known cost, or with no reported cost at all."""

    def __init__(self, cost_usd: float, *, cost_known: bool = True) -> None:
        self._cost = cost_usd
        self._known = cost_known
        self.asked = 0

    @property
    def name(self) -> str:
        """The adapter id."""
        return "engine"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer with the usage this engine was built with."""
        self.asked += 1
        return AskAnswer(
            text="answer",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="engine", model=None, at=AT),
            usage=Usage(cost_usd=self._cost, cost_known=self._known),
        )


@pytest.mark.anyio
async def test_a_settled_ask_charges_its_actual_cost(tmp_path: Path) -> None:
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        gate = MoneyAgent(
            _Answering(0.004),
            LedgerMonetary(store),
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        )
        await gate.ask(_request(_terms()))
        balance = await store.daily("owner-space", at=AT)
        assert balance is not None
        assert (balance.settled, balance.pending, balance.unknown) == (4_000, 0, 0)


@pytest.mark.anyio
async def test_an_exhausted_dispatch_refuses_before_any_egress(tmp_path: Path) -> None:
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        # No reported cost keeps each reservation held, so the ceiling fills as it would while
        # earlier attempts are still unmeasured.
        engine = _Answering(0.0, cost_known=False)
        gate = MoneyAgent(
            engine, LedgerMonetary(store), attempt_ceiling_micro_usd=CEILING, clock=lambda: AT
        )
        terms = _terms()
        for _ in range(DISPATCH // (CEILING * REASK_RESERVE)):
            await gate.ask(_request(terms))
        with pytest.raises(BudgetExhaustedError) as caught:
            await gate.ask(_request(terms))
        assert caught.value.calls == 0, "a refused attempt sent nothing"
        assert engine.asked == DISPATCH // (CEILING * REASK_RESERVE)
        balance = await store.dispatch("dispatch-1")
        assert balance is not None
        assert balance.settled + balance.pending + balance.unknown <= DISPATCH


@pytest.mark.anyio
async def test_a_ceiling_that_changed_refuses_rather_than_admitting(tmp_path: Path) -> None:
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        await LedgerMonetary(store).reserve(_terms(), "attempt-1", at=AT, amount_micro_usd=1_000)
        with pytest.raises(UnverifiableBudgetError) as caught:
            await LedgerMonetary(store).reserve(
                _terms(DISPATCH + 1), "attempt-2", at=AT, amount_micro_usd=1_000
            )
        assert caught.value.calls == 0


@pytest.mark.anyio
async def test_an_unmeasured_attempt_still_holds_its_money_after_a_restart(tmp_path: Path) -> None:
    """#157 B4: the liability is durable, so a crash cannot hand the same money out twice."""
    path = tmp_path / "ppma.sqlite"
    async with SqliteMonetaryBudget(path) as store:
        engine = _Answering(0.0, cost_known=False)
        await MoneyAgent(
            engine, LedgerMonetary(store), attempt_ceiling_micro_usd=CEILING, clock=lambda: AT
        ).ask(_request(_terms()))
        assert (await store.dispatch("dispatch-1")) is not None
    async with SqliteMonetaryBudget(path) as restarted:
        balance = await restarted.dispatch("dispatch-1")
        assert balance is not None
        assert balance.unknown == CEILING * REASK_RESERVE, "an unmeasured attempt is not refunded"
        gate = MoneyAgent(
            _Answering(0.0, cost_known=False),
            LedgerMonetary(restarted),
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        )
        await gate.ask(_request(_terms()))
        with pytest.raises(BudgetExhaustedError) as caught:
            await gate.ask(_request(_terms()))
        assert caught.value.calls == 0, "the restarted process refuses on the first process's spend"


@pytest.mark.anyio
async def test_an_undecidable_ledger_refuses_with_nothing_sent(tmp_path: Path) -> None:
    async with SqliteMonetaryBudget(tmp_path / "ppma.sqlite") as store:
        bridge = LedgerMonetary(store)
    # The store is closed now: admission cannot be decided, so no call may be sent.
    with pytest.raises(UnverifiableBudgetError) as caught:
        await bridge.reserve(_terms(), "attempt-1", at=AT, amount_micro_usd=1_000)
    assert caught.value.calls == 0
