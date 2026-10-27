"""#154's acceptance test: a System-2 flood never costs the exit check its deadline.

The two guarantees the issue asks for, proven where they meet: the pool reserves System-1
headroom, so a flood of open work cannot take the slot the check needs, and the check carries a
deadline of its own, so a check that cannot get a slot is answered by the rule within that
deadline instead of waiting behind work that has no deadline to miss.

``PooledAgent`` keeps its own clock (the wall time a deadline is measured against), so these
tests hand it the suite's fixed ``NOW``: the deadline the Core sets from the same instant then
has five seconds to run against, as it does in a deployment.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any

import pytest

from ppma.core.commander.commander import Commander
from ppma.core.commander.exit_check import EXIT_SECONDS, RECHECK
from ppma.core.expiry import ExpiryPolicy
from ppma.core.plugins.registry import PluginRegistry
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    JsonShape,
    OptionsShape,
    ServiceClass,
)
from ppma.storage.adapters.memory import InMemoryStateStore
from tests.core.commander.helpers import (
    NOW,
    SPACE,
    at,
    clock,
    entry,
    entry_delta,
    health_manifest,
    ids,
    seed,
    seed_system,
    work_delta,
)

S2_TASK = "ingest.extract"
"""The flood's task name: an open ask, which the pool classes as System 2."""

S1_HOLD = "hold.system1"
"""A closed-option ask used to occupy a System-1 slot without being the check itself."""


class _Blocking(FakeAgent):
    """A fake whose named tasks hold their slot until ``release`` is set."""

    def __init__(self, answers: dict[str, Any], *, hold: set[str]) -> None:
        super().__init__(answers, clock=clock)
        self.hold = hold
        self.inside: list[str] = []
        self.release = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task in self.hold:
            self.inside.append(request.task)
            await self.release.wait()
        return await super().ask(request)


def _s2(index: int) -> AskRequest:
    """One ask of the flood: open work with no deadline of its own."""
    return AskRequest(
        task=S2_TASK,
        instructions="flood",
        question=f"extract {index}",
        shape=JsonShape({"type": "object", "properties": {}}),
    )


def _s1() -> AskRequest:
    """Another closed choice, so the System-1 lane itself can be saturated."""
    return AskRequest(
        task=S1_HOLD,
        instructions="hold",
        question="hold the lane",
        shape=OptionsShape(("hold", "release")),
    )


async def _seeded() -> InMemoryStateStore:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry("s1", until=at(-1))),
            work_delta("c1", about=("s1",), status="answered", answer={"status": "executed"}),
        ],
    )
    return state


async def _waiting(pool: PooledAgent, klass: ServiceClass, count: int) -> None:
    """Wait until ``count`` asks of ``klass`` are really inside the pool."""
    for _ in range(1000):
        if pool.in_flight[klass] >= count:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"the pool never held {count} {klass.value} asks")


def _checker(state: InMemoryStateStore, agent: Any) -> Commander:
    return Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
    )


@pytest.mark.anyio
async def test_a_system_2_flood_does_not_delay_the_exit_check() -> None:
    """Headroom is the guarantee: while System-2 work holds its share, the check still answers."""
    engine = _Blocking({"command.exit_check": "keep_hour"}, hold={S2_TASK})
    # Two slots for open work and none spare: only the reserved headroom can serve the check.
    pool = PooledAgent(engine, capacity=2, system1_headroom=1, clock=clock)
    state = await _seeded()
    flood = [asyncio.create_task(pool.ask(_s2(index))) for index in range(4)]
    try:
        await _waiting(pool, ServiceClass.SYSTEM2, 1)
        await asyncio.sleep(0)
        inside = list(engine.inside)
        started = time.monotonic()
        verdict = await _checker(state, pool).exit_check(SPACE, "s1")
        elapsed = time.monotonic() - started
    finally:
        engine.release.set()
        await asyncio.gather(*flood)

    assert elapsed < EXIT_SECONDS, "the check waited behind open work"
    assert inside == [S2_TASK], "the flood was still holding its slots when the check ran"
    assert verdict.verdict == "keep"
    assert verdict.skipped is None, "a slot was there: no rule answer was needed"
    assert "command.exit_check" in {request.task for request in engine.requests}


@pytest.mark.anyio
async def test_a_check_that_cannot_get_a_slot_is_answered_by_the_rule() -> None:
    """The deadline's guarantee: no slot by then means the rule answers, not a longer wait."""
    engine = _Blocking({"command.exit_check": "keep_hour"}, hold={S1_HOLD})
    # The lane is saturated by another System-1 ask, and the pool's clock is already at the
    # deadline the check sets: waiting for the slot would be waiting past the budget.
    pool = PooledAgent(
        engine,
        capacity=1,
        system1_headroom=0,
        clock=lambda: NOW + timedelta(seconds=EXIT_SECONDS),
    )
    state = await _seeded()
    holder = asyncio.create_task(pool.ask(_s1()))
    try:
        await _waiting(pool, ServiceClass.SYSTEM1, 1)
        started = time.monotonic()
        verdict = await _checker(state, pool).exit_check(SPACE, "s1")
        elapsed = time.monotonic() - started
    finally:
        engine.release.set()
        await asyncio.gather(holder)

    assert elapsed < EXIT_SECONDS, "a missed deadline must answer at once, never wait"
    assert verdict.verdict == "keep"
    assert verdict.until == NOW + RECHECK
    assert verdict.skipped is not None, "the facade must record the miss"
    assert verdict.cost.calls == 0, "nothing was sent, so nothing was charged"
    assert [request.task for request in engine.requests] == [S1_HOLD], (
        "the refused check must never reach the engine"
    )
