"""One ask, two engines, one committed decision (A31).

The row's open claim is that a decision which was repaired or rerouted is still submitted once:
the answer cost more than one physical call, but the action it carries reaches the ledger once.

Where a repair lives decides what can be pinned where. ``command.decide`` has no retry of its own
in the Core: ``asking.json`` raises ``AnswerShapeError`` and the Commander turns that into a
skipped proposal recorded under rule 9, so a decision only reaches a commit through the single
answer the adapter returned. The physical re-ask a shape failure costs belongs to the adapter, and
that cap is already pinned at its own level (``tests/hyper_agent/conformance/
test_physical_reask_counts.py:43``).

What nothing pinned is the *switch*: ``local_router`` lists ``AnswerShapeError`` in ``_SWITCHABLE``,
so a local answer that never fits hands the same ask to the API leg. One logical decide is then
answered by two engines, and the answer the Core sees is the second leg's with the first leg's
spend folded in. This test drives that through a real Core and a real wake over in-memory stores,
and counts what was written: one decision record, one command record, one work record — the counts
that would each read two if the action were submitted twice. The command record says the spend in
its own words, because the basis it carries is the answer's: ``calls=2`` for the one action, which
is the pair of engines in the record a reader actually sees.
"""

from __future__ import annotations

from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.ports import AnswerShapeError, AskAnswer, AskRequest
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.ids import new_ulid
from tests.core.facade.test_fast_wake import (
    DIET_MANIFEST,
    FAST_SCRIPT,
    NOW,
    Built,
    _handle,
    _meal,
    _records,
    _wake,
)
from tests.hyper_agent.adapters.agents.test_local_router import _router, _view

pytestmark = pytest.mark.anyio

DECIDE = "command.decide"
COMMANDS = "commands/"
WORK = "surface/work/"
DECISIONS = "decisions/"


class _NeverFits:
    """The local leg: every answer it returns breaks the shape it was asked for.

    One ask, one failure. A shape re-ask that finds the second answer wrong as well is the
    adapter's own repair, and the exception it leaves behind carries both calls in ``calls``; the
    count that repair spends is pinned where the repair lives, not here. What this leg provides is
    the failure a router must survive without paying for the decision twice.
    """

    def __init__(self) -> None:
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The engine id the router attributes the refusal to."""
        return "local"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        raise AnswerShapeError("the local engine's answer did not fit its shape")


def _decides(requests: list[AskRequest]) -> list[AskRequest]:
    return [request for request in requests if request.task == DECIDE]


async def _build() -> tuple[Built, _NeverFits, FakeAgent]:
    """A real Core whose one agent is a router: a local leg that never fits, an API that answers.

    The view declares a window that fits the decide ask on purpose. With no room declared, every
    background task — ``command.decide`` among them — is dropped before it is sent (§20 R13), and
    the router would never hand this ask to the local leg at all: the test would then pin the size
    filter while claiming to pin the switch.
    """
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    api = FakeAgent(FAST_SCRIPT, clock=lambda: NOW)
    local = _NeverFits()
    core = wire_core(
        committer,
        state,
        ledger,
        _router(api, local, _view(window=131072), stats=SwitchStats(clock=lambda: NOW)),
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=new_ulid,
    ).core
    await core.register_manifest(DIET_MANIFEST)
    built = Built(core=core, ledger=ledger, state=state, committer=committer, agent=api)
    return built, local, api


def _keys(rows: list[Any]) -> set[str]:
    return {row.key for row in rows}


async def test_a_decide_answered_after_the_local_leg_failed_issues_one_command() -> None:
    built, local, api = await _build()
    message = _meal()
    handled = await _handle(built, message)
    decisions_before = _keys(await _records(built, DECISIONS))

    wake = await _wake(built, handled, message)

    assert wake is not None, "the wake the surface change queued ran"
    assert [request.task for request in local.seen].count(DECIDE) == 1, (
        "the local leg was handed the decision and failed it: the switch is exercised, not bypassed"
    )
    assert len(_decides(api.requests)) == 1, "the API leg answered that one decision, once"
    decided = _keys(await _records(built, DECISIONS)) - decisions_before
    assert len(decided) == 1, f"the switch cost a second committed decision: {sorted(decided)}"
    (decision,) = [row for row in await _records(built, DECISIONS) if row.key in decided]
    assert decision.value["kind"] == "issue_command", "the one decision is the command's own"
    costs = [ref["ref"] for ref in decision.value["basis"] if ref["kind"] == "cost"]
    assert costs, "the decision records what it cost"
    assert costs[0].startswith("calls=2 "), (
        f"the decision that issued the command does not say its answer cost two calls: {costs}"
    )
    assert len(await _records(built, COMMANDS)) == 1, "the decision's command was issued once"
    assert len(await _records(built, WORK)) == 1, "and it holds one slot on the surface"
