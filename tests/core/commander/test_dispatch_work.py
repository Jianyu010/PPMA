"""A dispatch's exact Worker key, derived by the Core from its bound entries (#914)."""

import asyncio
from typing import Any

from ppma.core.commander.proposal import CommandProposal
from ppma.core.surface.entry import Entry
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from tests.core.commander.helpers import (
    HEALTH,
    SPACE,
    clock,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    shell_manifest,
    woke,
)


def _goal(entry_id: str) -> Entry:
    return entry(entry_id, "Run 20 km a week", category="goal")


async def _dispatch(about: list[str], *entries: Entry) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health app."})
    await seed(state, SPACE, [entry_delta(entry("s1")), *(entry_delta(e) for e in entries)])
    answer: Any = decide(dispatch={"goal": "Plan the week's runs", "about": about})
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(("surface_change",), ("s1",)))


def test_a_dispatch_bound_to_one_goal_serves_its_entry() -> None:
    proposal = asyncio.run(_dispatch(["g1", "s1"], _goal("g1")))
    assert proposal.dispatch is not None
    assert proposal.dispatch.work == "entry:g1"


def test_a_dispatch_bound_to_two_goals_serves_no_single_work() -> None:
    proposal = asyncio.run(_dispatch(["g1", "g2"], _goal("g1"), _goal("g2")))
    assert proposal.dispatch is not None
    assert proposal.dispatch.work is None


def test_a_dispatch_bound_to_no_work_has_no_key() -> None:
    proposal = asyncio.run(_dispatch(["s1"], _goal("g1")))
    assert proposal.dispatch is not None
    assert proposal.dispatch.work is None
