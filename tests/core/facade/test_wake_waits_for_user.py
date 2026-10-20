"""A Commander wake waits for a user's intake already in flight, so one decide sees both (#926).

Two requests posted together: the first's intake commits its wake record while the second's
intake still holds the ingest lock. Without the wait, the first wake's decide starts at once and
the second request either waits for that whole decide and then a decide of its own, or commits
during it and makes it ask again (spec §15). With it, the wake starts its decide once the user's
intake has committed, and that one decide answers both.
"""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.facade import EpistemicCore
from ppma.core.triggers import BACKGROUND, INTERACTIVE, EventTrigger, SurfaceChangedTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
SPACE = "space1"

INTAKE = {
    "records": [{"category": "episode", "text": "User asked", "data": {}, "asserted": True}],
    "other_categories": [],
    "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 1.0}, "reason": "asked"}],
    "deviations": [],
}
SILENT: dict[str, Any] = {
    "review": "nothing to do",
    "commands": [],
    "dispatch": None,
    "plans": [],
    "unmet": [],
    "silence": "nothing worth doing",
}


def request(index: int, text: str) -> Message:
    return Message(
        id=f"01J0000000000000000000RQ{index:02d}",
        kind=Kind.EVENT,
        type="user.request",
        space=SPACE,
        source=Source(app="inbox", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"text": text},
    )


class Holding(FakeAgent):
    """A fake agent that holds an intake back until its event's release is set."""

    def __init__(self, releases: Mapping[str, asyncio.Event]) -> None:
        super().__init__({"ingest.intake": INTAKE, "command.decide": SILENT}, clock=lambda: NOW)
        self._releases = dict(releases)
        self.arrived: set[str] = set()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "ingest.intake":
            event = block_value(request, "EVENT")
            event_id = event.get("id") if isinstance(event, Mapping) else None
            if isinstance(event_id, str):
                self.arrived.add(event_id)
                release = self._releases.get(event_id)
                if release is not None:
                    await release.wait()
        return await super().ask(request)


def _core(agent: Holding) -> tuple[EpistemicCore, InMemoryStateStore]:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    core = wire_core(
        committer,
        state,
        ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=new_ulid,
    ).core
    return core, state


async def _intake(core: EpistemicCore, message: Message) -> Handled:
    ingested = await core.ingest(message)
    return await core.handle(EventTrigger(SPACE, ingested.entry.seq, message), INTERACTIVE)


async def _wake(core: EpistemicCore, state: InMemoryStateStore) -> Handled:
    """The Runtime's wake after an intake: a surface change over the pending wake records."""
    pending = await state.list(SPACE, prefix=WAKE_PREFIX)
    trigger = SurfaceChangedTrigger(
        SPACE, tuple(record.key for record in pending), NOW, await state.version(SPACE)
    )
    return await core.handle(trigger, INTERACTIVE)


async def _until(predicate: Any) -> None:
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


def _decides(agent: Holding) -> list[AskRequest]:
    return [asked for asked in agent.requests if asked.task == "command.decide"]


async def test_a_wake_waits_for_a_users_intake_in_flight_and_decides_once() -> None:
    first = request(1, "What do you know about me?")
    second = request(2, "Move that reminder to Friday instead.")
    held = asyncio.Event()
    agent = Holding({second.id: held})
    core, state = _core(agent)

    await _intake(core, first)
    second_intake = asyncio.create_task(_intake(core, second))
    await _until(lambda: second.id in agent.arrived)  # the user's intake holds the ingest lock

    first_wake = asyncio.create_task(_wake(core, state))
    for _ in range(20):
        await asyncio.sleep(0)
    assert _decides(agent) == [], "the wake decided while a user's intake was still in flight"
    # The wait holds no command lock: a due plan step or another wake is not kept waiting.
    assert not core._command_lock(SPACE).locked()

    held.set()
    await second_intake
    second_wake = asyncio.create_task(_wake(core, state))
    await asyncio.gather(first_wake, second_wake)

    (decide,) = _decides(agent)
    woke_by = str(block_value(decide, "WOKE_BY"))
    assert first.id in woke_by, "the one decide answers the first request"
    assert second.id in woke_by, "and the second, posted with it"


async def test_background_intake_in_flight_does_not_hold_a_wake() -> None:
    """Only a user's intake is waited for: background work never delays a wake."""
    first = request(1, "What do you know about me?")
    second = request(2, "Move that reminder to Friday instead.")
    held = asyncio.Event()
    agent = Holding({second.id: held})
    core, state = _core(agent)

    await _intake(core, first)
    ingested = await core.ingest(second)
    background = asyncio.create_task(
        core.handle(EventTrigger(SPACE, ingested.entry.seq, second), BACKGROUND)
    )
    await _until(lambda: second.id in agent.arrived)

    await asyncio.wait_for(_wake(core, state), timeout=5)
    assert len(_decides(agent)) == 1, "the wake decided without waiting for background intake"

    held.set()
    await background
