"""Tests for ``MoneyAgent``: a paid attempt is reserved before it is sent (#157 B2)."""

import asyncio
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents.money import REASK_RESERVE, MoneyAgent
from ppma.hyper_agent.adapters.replay.cassette import ReplayMiss
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    ModelProvenance,
    TextShape,
    TransientInferenceError,
    UnverifiableBudgetError,
    Usage,
)
from ppma.hyper_agent.ports.money import MoneyTerms

AT = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
CEILING = 40_000  # micro-USD for one attempt


def _terms(prefix: str = "dispatch-1") -> MoneyTerms:
    return MoneyTerms(
        space="owner-space",
        dispatch_id="dispatch-1",
        daily_ceiling_micro_usd=1_000_000,
        dispatch_ceiling_micro_usd=500_000,
        attempt_prefix=prefix,
    )


class _Ledger:
    """A ledger that records what happened to each attempt, and can refuse admission."""

    def __init__(self, *, refuse: bool = False, settle_fails: bool = False) -> None:
        self.reserved: list[tuple[str, int]] = []
        self.settled: list[tuple[str, int]] = []
        self.unknown: list[str] = []
        self.unsent: list[str] = []
        self._refuse = refuse
        self._settle_fails = settle_fails

    async def reserve(
        self, terms: MoneyTerms, attempt_id: str, *, at: datetime, amount_micro_usd: int
    ) -> None:
        """Hold the attempt, or refuse it."""
        assert at is AT
        if self._refuse:
            raise BudgetExhaustedError("the dispatch ceiling is spent")
        self.reserved.append((attempt_id, amount_micro_usd))

    async def settle(self, attempt_id: str, *, actual_micro_usd: int) -> None:
        """Record the reported cost."""
        if self._settle_fails:
            raise RuntimeError("the database is busy")
        self.settled.append((attempt_id, actual_micro_usd))

    async def mark_unknown(self, attempt_id: str) -> None:
        """Keep the reservation."""
        self.unknown.append(attempt_id)

    async def release_unsent(self, attempt_id: str) -> None:
        """Release a proven unsent attempt."""
        self.unsent.append(attempt_id)


class _Engine:
    """An engine that answers with ``cost_usd`` (or reports no cost), or raises ``failure``."""

    def __init__(
        self,
        *,
        cost_usd: float = 0.0,
        cost_known: bool = True,
        failure: BaseException | None = None,
        ledger: _Ledger | None = None,
    ) -> None:
        self._cost_usd = cost_usd
        self._cost_known = cost_known
        self._failure = failure
        self._ledger = ledger
        self.reserved_when_asked: list[tuple[str, int]] | None = None
        self.asked = 0

    @property
    def name(self) -> str:
        """The adapter id."""
        return "engine"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Record how many reservations existed when the call started, then answer or fail."""
        self.asked += 1
        self.reserved_when_asked = [] if self._ledger is None else list(self._ledger.reserved)
        if self._failure is not None:
            raise self._failure
        return AskAnswer(
            text="answer",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="engine", model=None, at=AT),
            usage=Usage(cost_usd=self._cost_usd, cost_known=self._cost_known),
        )


def _request(money: MoneyTerms | None = None) -> AskRequest:
    return AskRequest(
        task="mission.run", instructions="i", question="q", shape=TextShape(), money=money
    )


@pytest.mark.anyio
async def test_an_ask_without_money_terms_reserves_nothing() -> None:
    ledger = _Ledger()
    engine = _Engine(ledger=ledger)
    answer = await MoneyAgent(
        engine, ledger, attempt_ceiling_micro_usd=CEILING, clock=lambda: AT
    ).ask(_request())
    assert answer.text == "answer"
    assert ledger.reserved == [], "a System-1, replay or uncapped ask spends no money"


@pytest.mark.anyio
async def test_a_paid_ask_is_reserved_before_it_is_sent() -> None:
    ledger = _Ledger()
    engine = _Engine(ledger=ledger)
    await MoneyAgent(engine, ledger, attempt_ceiling_micro_usd=CEILING, clock=lambda: AT).ask(
        _request(_terms())
    )
    assert len(engine.reserved_when_asked or []) == 1, "the reservation exists before the call"
    ((attempt, amount),) = ledger.reserved
    assert amount == CEILING * REASK_RESERVE, "one attempt may make its one shape re-ask"
    assert attempt.startswith("dispatch-1:")


@pytest.mark.anyio
async def test_each_ask_reserves_its_own_attempt() -> None:
    ledger = _Ledger()
    gate = MoneyAgent(
        _Engine(ledger=ledger), ledger, attempt_ceiling_micro_usd=CEILING, clock=lambda: AT
    )
    await gate.ask(_request(_terms()))
    await gate.ask(_request(_terms()))
    ids = [attempt for attempt, _ in ledger.reserved]
    assert len(set(ids)) == 2, "a retried ask is a new attempt, never a reused charge"


@pytest.mark.anyio
async def test_a_reported_cost_settles_the_attempt() -> None:
    ledger = _Ledger()
    await MoneyAgent(
        _Engine(cost_usd=0.0125, ledger=ledger),
        ledger,
        attempt_ceiling_micro_usd=CEILING,
        clock=lambda: AT,
    ).ask(_request(_terms()))
    assert ledger.settled == [(ledger.reserved[0][0], 12_500)]
    assert ledger.unknown == []


@pytest.mark.anyio
async def test_a_reported_zero_cost_is_settled_not_released() -> None:
    ledger = _Ledger()
    await MoneyAgent(
        _Engine(cost_usd=0.0, ledger=ledger),
        ledger,
        attempt_ceiling_micro_usd=CEILING,
        clock=lambda: AT,
    ).ask(_request(_terms()))
    assert ledger.settled == [(ledger.reserved[0][0], 0)], "a sent call that cost nothing is known"
    assert ledger.unsent == [], "a zero-cost sent call is not an unsent one"


@pytest.mark.anyio
async def test_an_unreported_cost_keeps_its_reservation() -> None:
    ledger = _Ledger()
    await MoneyAgent(
        _Engine(cost_known=False, ledger=ledger),
        ledger,
        attempt_ceiling_micro_usd=CEILING,
        clock=lambda: AT,
    ).ask(_request(_terms()))
    assert ledger.unknown == [ledger.reserved[0][0]]
    assert ledger.settled == []


@pytest.mark.anyio
async def test_a_failure_after_a_call_keeps_its_reservation() -> None:
    ledger = _Ledger()
    failure = TransientInferenceError("the model timed out")
    failure.calls = 2
    with pytest.raises(TransientInferenceError):
        await MoneyAgent(
            _Engine(failure=failure, ledger=ledger),
            ledger,
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        ).ask(_request(_terms()))
    assert ledger.unknown == [ledger.reserved[0][0]], "egress that was not measured is retained"


@pytest.mark.anyio
async def test_a_preflight_failure_sends_nothing_and_releases() -> None:
    ledger = _Ledger()
    failure = UnverifiableBudgetError("no verified ceiling")
    with pytest.raises(UnverifiableBudgetError):
        await MoneyAgent(
            _Engine(failure=failure, ledger=ledger),
            ledger,
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        ).ask(_request(_terms()))
    assert ledger.unsent == [ledger.reserved[0][0]]
    assert ledger.unknown == []


@pytest.mark.anyio
async def test_a_replay_miss_releases_its_reservation() -> None:
    ledger = _Ledger()
    with pytest.raises(ReplayMiss):
        await MoneyAgent(
            _Engine(failure=ReplayMiss("nothing recorded"), ledger=ledger),
            ledger,
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        ).ask(_request(_terms()))
    assert ledger.unsent == [ledger.reserved[0][0]]


@pytest.mark.anyio
async def test_a_cancelled_ask_keeps_its_reservation() -> None:
    ledger = _Ledger()
    with pytest.raises(asyncio.CancelledError):
        await MoneyAgent(
            _Engine(failure=asyncio.CancelledError(), ledger=ledger),
            ledger,
            attempt_ceiling_micro_usd=CEILING,
            clock=lambda: AT,
        ).ask(_request(_terms()))
    assert ledger.unknown == [ledger.reserved[0][0]]


@pytest.mark.anyio
async def test_a_refused_admission_sends_nothing_and_reports_no_calls() -> None:
    ledger = _Ledger(refuse=True)
    engine = _Engine(ledger=ledger)
    with pytest.raises(BudgetExhaustedError) as caught:
        await MoneyAgent(engine, ledger, attempt_ceiling_micro_usd=CEILING, clock=lambda: AT).ask(
            _request(_terms())
        )
    assert caught.value.calls == 0, "nothing was sent, so nothing was spent"
    assert engine.asked == 0


@pytest.mark.anyio
async def test_a_ledger_failure_while_settling_still_returns_the_answer() -> None:
    ledger = _Ledger(settle_fails=True)
    answer = await MoneyAgent(
        _Engine(cost_usd=0.01, ledger=ledger),
        ledger,
        attempt_ceiling_micro_usd=CEILING,
        clock=lambda: AT,
    ).ask(_request(_terms()))
    assert answer.text == "answer", "the money is spent whether or not the ledger recorded it"
    assert ledger.settled == [], "the failed step left the reservation pending, not refunded"


@pytest.mark.parametrize("ceiling", [0, -1])
def test_an_attempt_needs_a_positive_ceiling(ceiling: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        MoneyAgent(_Engine(), _Ledger(), attempt_ceiling_micro_usd=ceiling, clock=lambda: AT)


@pytest.mark.parametrize(
    "field", ["space", "dispatch_id", "attempt_prefix", "daily_ceiling_micro_usd"]
)
def test_money_terms_reject_an_unusable_value(field: str) -> None:
    values: dict[str, object] = {
        "space": "owner-space",
        "dispatch_id": "dispatch-1",
        "daily_ceiling_micro_usd": 1_000_000,
        "dispatch_ceiling_micro_usd": 500_000,
        "attempt_prefix": "dispatch-1",
    }
    values[field] = "" if isinstance(values[field], str) else -1
    with pytest.raises(ValueError, match=field):
        MoneyTerms(**values)  # type: ignore[arg-type]
