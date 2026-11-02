"""#154's acceptance for the other System-1 task: the gate never waits, whatever the flood.

The gate is the Ingestor's first ask and System 1 by task (#1843), so the same two guarantees the
exit check has are checked here where they meet the Core: while open work holds the pool, the gate
still gets its slot; and when the System-1 lane itself is taken, the gate is refused by the
deployment's own ask bound rather than queueing past it, and the Ingestor records the miss by rule
instead of holding the event forever.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from ppma.core.ingestor import Ingestor
from ppma.core.plugins.registry import PluginRegistry
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.ports import AskAnswer, AskRequest, JsonShape, OptionsShape, ServiceClass
from ppma.storage.adapters.memory import InMemoryStateStore
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    clock,
    gate,
    ids,
    message,
)

S2_TASK = "ingest.extract"
"""The flood's task name: an open ask, which the pool classes as System 2."""

S1_HOLD = "hold.system1"
"""A closed-option ask that occupies the System-1 lane without being the gate."""

GATE_SECONDS = 0.01
"""The deployment's ask bound when the lane is taken: waited out, never queued through."""

FLOOD_SECONDS = 60.0
"""The flood's own bound: long enough that it waits for a slot, as a real extraction would."""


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
    """One ask of the flood: open work, as the Ingestor's extraction would be."""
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


def _ingestor(agent: Any) -> Ingestor:
    state = InMemoryStateStore(clock=clock)
    return Ingestor(state, agent, PluginRegistry(state), clock=clock, ids=ids())


async def _waiting(pool: PooledAgent, klass: ServiceClass, count: int) -> None:
    """Wait until ``count`` asks of ``klass`` are really inside the pool."""
    for _ in range(1000):
        if pool.in_flight[klass] >= count:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"the pool never held {count} {klass.value} asks")


@pytest.mark.anyio
async def test_a_system_2_flood_does_not_delay_the_gate() -> None:
    """Headroom is the guarantee: while open work holds its share, the gate still answers."""
    engine = _Blocking({"ingest.gate": gate("noise", [], "a heartbeat")}, hold={S2_TASK})
    # Two slots for open work and none spare: only the reserved headroom can serve the gate.
    pool = PooledAgent(
        engine, capacity=2, system1_headroom=1, clock=clock, ask_seconds=FLOOD_SECONDS
    )
    ingestor = _ingestor(pool)
    flood = [asyncio.create_task(pool.ask(_s2(index))) for index in range(4)]
    try:
        await _waiting(pool, ServiceClass.SYSTEM2, 1)
        await asyncio.sleep(0)
        inside = list(engine.inside)
        started = time.monotonic()
        proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
        elapsed = time.monotonic() - started
    finally:
        engine.release.set()
        await asyncio.gather(*flood)

    assert elapsed < 1.0, "the gate waited behind open work"
    assert inside == [S2_TASK], "the flood was still holding its slots when the gate ran"
    assert proposal.skipped is None
    assert proposal.rationale.startswith("noise: a heartbeat")
    assert "ingest.gate" in {request.task for request in engine.requests}


@pytest.mark.anyio
async def test_a_gate_that_cannot_get_a_slot_is_recorded_by_the_rule() -> None:
    """The bound's half: the lane is taken, so the Core records the miss, it does not wait."""
    engine = _Blocking({"ingest.gate": gate()}, hold={S1_HOLD})
    # The lane is saturated by another System-1 ask for longer than the gate's own bound: the
    # gate cannot get a slot inside the time the deployment allowed it.
    pool = PooledAgent(
        engine, capacity=1, system1_headroom=0, clock=clock, ask_seconds=GATE_SECONDS
    )
    ingestor = _ingestor(pool)
    holder = asyncio.create_task(pool.ask(_s1()))
    try:
        await _waiting(pool, ServiceClass.SYSTEM1, 1)
        started = time.monotonic()
        proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
        elapsed = time.monotonic() - started
    finally:
        engine.release.set()
        await asyncio.gather(holder)

    assert elapsed < 1.0, "a gate that missed its bound must be refused, never wait for it"
    assert proposal.skipped == "ingest.gate: no system1 slot before the ask's deadline"
    assert proposal.deltas == (), "a refused gate changes nothing on its own"
    assert [request.task for request in engine.requests] == [S1_HOLD], (
        "the refused gate must never reach the engine"
    )
