"""An engine that just failed drops out of its chains until it recovers (#156)."""

from __future__ import annotations

import pytest

from ppma.hyper_agent.adapters.agents.runtime import FAILURE_COOLDOWN, RuntimeAgent
from ppma.hyper_agent.ports.ask import AskRequest, TextShape
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, EngineUnavailableError
from tests.hyper_agent.adapters.agents.test_runtime_observer import StubAgent


class _Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        """Move time forward."""
        self.now += seconds


def _request(task: str = "ingest.extract") -> AskRequest:
    return AskRequest(task=task, instructions="test", question="test", shape=TextShape())


def _runtime() -> tuple[RuntimeAgent, _Clock, StubAgent, StubAgent]:
    clock = _Clock()
    runtime = RuntimeAgent(clock=clock)
    main, system1 = StubAgent("main"), StubAgent("system1")
    runtime.replace("main", main)
    runtime.replace("system1", system1)
    runtime.set_purpose("extract", "main", None, None)
    runtime.set_purpose("chat", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("extract", "chat")})
    return runtime, clock, main, system1


@pytest.mark.anyio
async def test_a_failed_engine_is_skipped_by_the_next_ask() -> None:
    runtime, _, main, _system1 = _runtime()
    main.failure = EngineUnavailableError("offline")
    assert (await runtime.ask(_request())).provenance.adapter == "system1"
    assert main.calls == 1
    main.failure = EngineUnavailableError("still offline")
    assert (await runtime.ask(_request())).provenance.adapter == "system1"
    assert main.calls == 1, "a down engine costs one failed call, not one per ask"


@pytest.mark.anyio
async def test_the_engine_returns_once_the_cooldown_ends() -> None:
    runtime, clock, main, system1 = _runtime()
    main.failure = EngineUnavailableError("offline")
    await runtime.ask(_request())
    clock.advance(FAILURE_COOLDOWN + 1.0)
    main.failure = None
    answer = await runtime.ask(_request())
    assert answer.provenance.adapter == "main", "a recovered engine is preferred again"
    assert main.calls == 2
    assert system1.calls == 1, "the chain answered from the second engine only while main was out"


@pytest.mark.anyio
async def test_a_success_clears_the_breaker_at_once() -> None:
    runtime, clock, main, _ = _runtime()
    main.failure = EngineUnavailableError("offline")
    await runtime.ask(_request())
    clock.advance(FAILURE_COOLDOWN + 1.0)
    main.failure = None
    assert (await runtime.ask(_request())).provenance.adapter == "main"
    assert (await runtime.ask(_request())).provenance.adapter == "main", "main answers again"


@pytest.mark.anyio
async def test_a_chain_whose_every_engine_failed_is_still_tried() -> None:
    runtime, _, main, system1 = _runtime()
    main.failure = EngineUnavailableError("offline")
    system1.failure = EngineUnavailableError("offline")
    with pytest.raises(EngineUnavailableError):
        await runtime.ask(_request())
    with pytest.raises(EngineUnavailableError):
        await runtime.ask(_request())
    assert (main.calls, system1.calls) == (2, 2), "with nothing to skip to, the chain still tries"


@pytest.mark.anyio
async def test_a_request_failure_does_not_open_the_breaker() -> None:
    runtime, _, main, system1 = _runtime()
    main.failure = BudgetExhaustedError("the ask's budget is spent")
    with pytest.raises(BudgetExhaustedError):
        await runtime.ask(_request())
    with pytest.raises(BudgetExhaustedError):
        await runtime.ask(_request())
    assert main.calls == 2, "a spent budget is a request failure, not an engine failure"
    assert system1.calls == 0


@pytest.mark.anyio
async def test_the_default_route_keeps_trying_a_failing_main() -> None:
    clock = _Clock()
    runtime = RuntimeAgent(clock=clock)
    main = StubAgent("main", EngineUnavailableError("offline"))
    runtime.replace("main", main)
    for _ in range(2):
        with pytest.raises(EngineUnavailableError):
            await runtime.ask(_request("command.decide"))
    assert main.calls == 2, "a route with one engine must keep trying it, not refuse"
