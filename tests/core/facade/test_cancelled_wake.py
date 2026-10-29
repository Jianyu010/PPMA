"""A30's other subject: a decision cancelled in flight publishes no command.

The row asks that a deadline expiring, a user cancel or a shutdown not keep publishing actions.
Two of its three subjects are pinned: the answer (a cancelled reply starts no second call and is not
remembered, ``tests/hyper_agent/adapters/agents/test_local_router.py:561``) and the waiter (a
cancelled waiter neither keeps nor blocks the lock, ``tests/core/facade/test_locks.py:35``). The
decision's own door had nothing - ``tests/test_cli_shutdown.py:61`` proves SIGTERM exits with a
stream open and no more than that.

This drives the real Core over in-memory stores and cancels the wake while ``command.decide`` is
being asked: the one stand-in is an agent that waits for a cancellation instead of answering, which
is what a model call in flight is. Three things are asserted, and each is a way this regresses. The
cancellation reaches the caller - a wake that caught ``BaseException`` to finish its bookkeeping
would return as if the model had said nothing, and "silence" is a decision that may publish. Nothing
was committed - no ledger event either: rule 9 records a *failed* ask and consumes its wake records
(``wake.py`` module docstring), and a stop the owner asked for is not that failure, so a
``ppma.trigger_failed`` here would report a fault where nothing went wrong. And the wake record is
still there to be retried, because a shut-down wake has not been decided and must run again when
the service comes back. No work record of kind ``command`` was written either: a decision nobody
finished is not an action, and that record is what the Runtime would deliver.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import wake_key
from ppma.core.commander.work import WORK_PREFIX, WorkRecord
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.facade import EpistemicCore
from ppma.core.facade.wake import WakeInput
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.surface.entry import Claim, Entry, Origin, Tier, Times
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskAnswer, AskRequest
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ids import new_ulid

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
SPACE = "space1"
SPACE_CHANGE = "surface_change"
DECIDE = "command.decide"
THURSDAY = "The dentist is on Thursday."


def _entry(entry_id: str, text: str) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="thing",
        claim=Claim(text=text),
        origin=Origin.USER,
        confidence=1.0,
        tier=Tier.SITUATION,
        until=NOW + timedelta(days=1),
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
    )


def _decide(review: str) -> dict[str, Any]:
    """The answer this wake would have given had it been left to finish."""
    return {
        "review": review,
        "commands": [],
        "dispatch": None,
        "plans": [],
        "unmet": [],
        "silence": None,
    }


def _json(item: Entry) -> Any:
    return item.model_dump(mode="json")


class _WaitsWhenAsked:
    """An agent that reaches ``command.decide`` and then waits, as a model call in flight does.

    ``reached`` is set once the ask is inside the wait, so the test cancels a running wake rather
    than racing it: cancelling before the ask would prove nothing about the decision. Every ask
    earlier than decide is answered by the wrapped ``FakeAgent``.
    """

    def __init__(self, inner: FakeAgent) -> None:
        self.inner = inner
        self.reached = asyncio.Event()
        self.cancelled = False

    @property
    def name(self) -> str:
        """The wrapped agent's id: this wrapper is not an engine of its own."""
        return self.inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task != DECIDE:
            return await self.inner.ask(request)
        self.reached.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("the decide ask was never cancelled")


@dataclass
class Built:
    """A real Core over in-memory stores, plus the handles needed to seed and inspect it."""

    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    agent: _WaitsWhenAsked


async def _seed(state: InMemoryStateStore, key: str, value: Any) -> None:
    await state.commit(
        SPACE,
        (StateChange(key=key, value=value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _build(script: Mapping[str, Any]) -> Built:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    agent = _WaitsWhenAsked(FakeAgent(script, clock=lambda: NOW))
    core = wire_core(
        Committer(ledger, state, clock=lambda: NOW),
        state,
        ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=new_ulid,
    ).core
    await _seed(state, entry_key("e1"), _json(_entry("e1", THURSDAY)))
    await _seed(
        state,
        wake_key("d1"),
        {"at": NOW.isoformat(), "kinds": [SPACE_CHANGE], "refs": ["e1"], "text": ""},
    )
    return Built(core=core, ledger=ledger, state=state, agent=agent)


async def _run(built: Built) -> Handled | None:
    return await built.core._wake.run(SPACE, trigger="test", extra=WakeInput(kinds=(SPACE_CHANGE,)))


async def _commands(built: Built) -> list[WorkRecord]:
    """Every command record the space holds: what a commit would have published."""
    records = await built.state.list(SPACE, prefix=WORK_PREFIX)
    return [WorkRecord.model_validate(item) for item in records]


async def test_a_decision_cancelled_while_it_is_asked_publishes_no_command() -> None:
    built = await _build({DECIDE: _decide("Nothing to change on e1.")})
    wake = asyncio.create_task(_run(built))
    await built.agent.reached.wait()

    wake.cancel()
    with pytest.raises(asyncio.CancelledError):
        await wake

    assert built.agent.cancelled, "the ask was cancelled where it was waiting, not somewhere else"
    commands = await _commands(built)
    assert commands == [], "a decision nobody finished published a command"
    assert await built.ledger.read(SPACE, after=0, limit=100) == [], (
        "the cancelled wake committed something: a decision that was never reached is not a record "
        "to keep, and a failure event would report a fault where the owner pressed stop"
    )
    wakes = await built.state.list(SPACE, prefix=wake_key(""))
    assert [record.key for record in wakes] == [wake_key("d1")], (
        "the cancelled wake consumed its record; a stop is not a decision, so the record stays "
        "for the next wake of this space to decide on"
    )
