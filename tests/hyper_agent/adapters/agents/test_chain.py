"""Tests for ``ChainAgent``: an ordered fallback chain over the ``ask`` port (#156)."""

import asyncio
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents.chain import ChainAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    ModelProvenance,
    NotClearedError,
    PermanentInferenceError,
    TextShape,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.errors import EngineUnavailableError

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


class _Engine:
    """An engine that either answers with its name or raises ``failure``."""

    def __init__(self, name: str, failure: Exception | None = None) -> None:
        self._name = name
        self._failure = failure
        self.asked = 0

    @property
    def name(self) -> str:
        """The adapter id, which the answer's provenance carries."""
        return self._name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer, or raise the failure this engine was built with."""
        self.asked += 1
        if self._failure is not None:
            raise self._failure
        return AskAnswer(
            text=self._name,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self._name, model=None, at=FIXED_TIME),
            usage=Usage(),
        )


def _request() -> AskRequest:
    return AskRequest(task="ingest.extract", instructions="i", question="q", shape=TextShape())


def _down(*, calls: int = 0, reason: str | None = None) -> EngineUnavailableError:
    error = EngineUnavailableError("the engine is offline")
    error.calls = calls
    error.reason = reason
    return error


def test_the_first_engine_answers_and_the_rest_are_not_asked() -> None:
    first, second = _Engine("first"), _Engine("second")
    answer = asyncio.run(ChainAgent([first, second]).ask(_request()))
    assert answer.text == "first"
    assert answer.provenance.adapter == "first"
    assert (first.asked, second.asked) == (1, 0)


def test_an_unavailable_engine_falls_through_to_the_next() -> None:
    first, second = _Engine("first", _down(calls=1)), _Engine("second")
    answer = asyncio.run(ChainAgent([first, second]).ask(_request()))
    assert answer.text == "second"
    assert answer.provenance.adapter == "second", "the switch is seen in who answered"
    assert answer.calls == 2, "the fallback answer carries what the unavailable engine spent"


def test_a_chain_of_one_behaves_like_the_engine_it_wraps() -> None:
    only = _Engine("only")
    chain = ChainAgent([only])
    assert chain.name == "chain"
    assert chain.engines == (only,)
    answer = asyncio.run(chain.ask(_request()))
    assert answer.text == "only"
    assert answer.calls == 1, "a first-try answer is charged exactly what the engine spent"


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (TransientInferenceError("the call timed out"), TransientInferenceError),
        (PermanentInferenceError("the request is malformed"), PermanentInferenceError),
        (BudgetExhaustedError("the ask's budget is spent"), BudgetExhaustedError),
        (NotClearedError("the engine is not cleared for this data"), NotClearedError),
    ],
)
def test_only_an_unavailable_engine_falls_through(
    failure: Exception, expected: type[Exception]
) -> None:
    first, second = _Engine("first", failure), _Engine("second")
    with pytest.raises(expected):
        asyncio.run(ChainAgent([first, second]).ask(_request()))
    assert second.asked == 0, "the next engine must not be asked for a failure it cannot fix"


def test_a_failure_at_the_second_engine_carries_the_first_engines_calls() -> None:
    first = _Engine("first", _down(calls=1))
    second = _Engine("second", BudgetExhaustedError("the ask's budget is spent"))
    with pytest.raises(BudgetExhaustedError) as raised:
        asyncio.run(ChainAgent([first, second]).ask(_request()))
    assert raised.value.calls == 2, "the spending of the unavailable engine is still this ask's"


def test_a_chain_with_no_available_engine_reports_every_attempt() -> None:
    first = _Engine("first", _down(calls=1, reason="connection refused"))
    second = _Engine("second", _down(calls=1, reason="the CLI is not installed"))
    with pytest.raises(EngineUnavailableError) as raised:
        asyncio.run(ChainAgent([first, second]).ask(_request()))
    assert raised.value.calls == 2, "every attempt's calls are added up, not just the last one's"
    assert raised.value.reason == "the CLI is not installed", "the last engine's own account wins"
    assert (first.asked, second.asked) == (1, 1)


def test_an_empty_chain_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one engine"):
        ChainAgent([])
