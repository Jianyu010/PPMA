"""A wake reruns when what it read changed, and stops when it keeps changing (§15, A21/A24).

Spec §15: "The Commander reads a surface version. It commits unless an entry it relied on … or an
open work record it saw changed meanwhile … Otherwise it reruns on the newer version." Two things
follow, and neither was pinned before this file:

- **A21** — an entry that changed while the model was thinking must not have the stale answer
  published: the wake asks a second time, on the newer surface, and that answer is decided.
- **A22** — a negative conclusion ("nothing conflicts") is only as good as the set it searched. An
  entry that *appeared* while the model was thinking is in no ``relied_on`` key — the review could
  not cite what did not exist — so re-checking old ids would publish the stale conclusion anyway.
  The wake must notice that the read set grew (handoff §7.3: "不只检查旧 ID").
- **A24** — the rerun is bounded (``RERUNS``). A writer active throughout every ask must cost one
  recorded outcome, not an endless run of asks and not a bare ``AssertionError``.

Both are driven through the real Core over in-memory stores, as the Runtime drives it: the only
stand-in is the agent, which writes to the space *after* answering, which is the race itself.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import wake_key
from ppma.core.commit import PPMA_TRIGGER_FAILED, Committer
from ppma.core.core import Handled
from ppma.core.facade import EpistemicCore
from ppma.core.facade.wake import RERUNS, WakeInput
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
FRIDAY = "The dentist moved to Friday."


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
    """A decision quoting the entry's id in its review, issuing no command.

    A review that names an entry is one of the ways a proposal relies on it (``relied_on``): the
    commit-time check then holds this decision to the version the ask read, which is the race both
    tests are about. Without the id the decision relies on nothing and any change passes.
    """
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


class _ChangesWhileAsked:
    """An agent that writes ``entry`` into the space right after answering an ask about it.

    The Commander reads the entry, asks, and commits only afterwards, so a write between the answer
    and the commit is the race spec §15 is about. ``times`` says how many asks still change it; a
    negative count changes it on every ask. ``key`` is the entry written: ``e1`` (the one the ask
    read) for a change, any other key for the entry that appears out of nowhere in A22.
    """

    def __init__(
        self,
        inner: FakeAgent,
        state: InMemoryStateStore,
        entry: Entry,
        *,
        times: int,
        key: str = "e1",
    ) -> None:
        self.inner = inner
        self._state = state
        self._entry = entry
        self._key = key
        self._left = times
        self.asked = 0

    @property
    def name(self) -> str:
        """The wrapped agent's id: this wrapper is not an engine of its own."""
        return self.inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self.inner.ask(request)
        if request.task != DECIDE:
            return answer
        self.asked += 1
        if self._left != 0:
            if self._left > 0:
                self._left -= 1
            await self._state.commit(
                SPACE,
                (StateChange(key=entry_key(self._key), value=_json(self._entry)),),
                CommitProvenance(
                    actor="test", trigger="changed-while-asked", decision_id=None, basis=(), at=NOW
                ),
            )
        return answer

    def asked_about(self) -> list[str]:
        """The surface each decide ask was given, in order."""
        return [
            "\n".join(block.content for block in request.context)
            for request in self.inner.requests
            if request.task == DECIDE
        ]


@dataclass
class Built:
    """A real Core over in-memory stores, plus the handles needed to seed and inspect it."""

    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    agent: _ChangesWhileAsked


async def _seed(state: InMemoryStateStore, key: str, value: Any) -> None:
    await state.commit(
        SPACE,
        (StateChange(key=key, value=value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _build(
    script: Mapping[str, Any],
    entry: Entry,
    *,
    times: int,
    key: str = "e1",
    text: str = "",
) -> Built:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    agent = _ChangesWhileAsked(
        FakeAgent(script, clock=lambda: NOW), state, entry, times=times, key=key
    )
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
        {"at": NOW.isoformat(), "kinds": [SPACE_CHANGE], "refs": ["e1"], "text": text},
    )
    return Built(core=core, ledger=ledger, state=state, agent=agent)


async def _run(built: Built) -> Handled | None:
    return await built.core._wake.run(SPACE, trigger="test", extra=WakeInput(kinds=(SPACE_CHANGE,)))


async def test_an_entry_that_changed_during_the_ask_is_not_decided_on_the_stale_read() -> None:
    # A21: the first answer was reached on a surface that no longer holds. Publishing it would act
    # on Thursday while the space says Friday, so the wake asks again - and the decision it commits
    # is the second answer's, reached on the newer text.
    built = await _build(
        {
            DECIDE: [
                _decide("Nothing to change on e1: Thursday stands."),
                _decide("Nothing to change on e1: it moved to Friday."),
            ]
        },
        _entry("e1", FRIDAY),
        times=1,
    )

    handled = await _run(built)

    assert handled is not None
    asks = built.agent.asked_about()
    assert len(asks) == 2, "the stale read was discarded and the wake asked again"
    assert "Thursday" in asks[0]
    assert "Friday" in asks[1], "the second ask read the entry as it is now"
    assert "Friday" in handled.decision.rationale, "the committed decision is the second answer's"
    assert await built.state.list(SPACE, prefix="surface/wake/") == [], "the wake record is spent"


CONFLICT = "Alex can't come on Saturday."


async def test_an_entry_that_appeared_during_the_ask_is_not_decided_on_the_old_read() -> None:
    # A22: the first answer reached a negative conclusion ("no conflict") on a surface that did not
    # hold e2 yet. e2 is in no relied_on key - the review cannot cite an entry that did not exist -
    # so re-checking old ids alone would publish the stale conclusion. The wake must notice that its
    # search would now find e2, and ask again on the newer surface.
    built = await _build(
        {
            DECIDE: [
                _decide("Nothing to change on e1: Saturday has no conflict."),
                _decide("Nothing to change on e1: Saturday has a conflict now."),
            ]
        },
        _entry("e2", CONFLICT),
        times=1,
        key="e2",
        text="Is Saturday still free?",
    )

    handled = await _run(built)

    assert handled is not None
    asks = built.agent.asked_about()
    assert len(asks) == 2, "an entry that appeared while the model was thinking reruns the ask"
    assert "can't come" not in asks[0], "the first ask could not read an entry that did not exist"
    assert "can't come" in asks[1], "the second ask searched the newer, larger surface"
    assert "no conflict" not in handled.decision.rationale, "the stale conclusion was not published"
    assert "conflict now" in handled.decision.rationale, (
        "the committed decision is the second answer's"
    )
    assert await built.state.list(SPACE, prefix="surface/wake/") == [], "the wake record is spent"


async def test_an_unrelated_entry_that_appeared_does_not_rerun_the_ask() -> None:
    # The scope is the search's, not the whole surface (A22). Intake that commits an entry sharing
    # no word with the wake must cost no second ask: checking the surface's set instead reran every
    # ask until ``RERUNS`` ran out, and a wake that never read a still surface drops the decision it
    # was about to make (tests/api/test_core_rules.py::test_rule_1… is the real path).
    built = await _build(
        {DECIDE: _decide("Nothing to change on e1: Saturday has no conflict.")},
        _entry("e2", "The plumber comes on Monday."),
        times=1,
        key="e2",
        text="Is Saturday still free?",
    )

    handled = await _run(built)

    assert built.agent.asked == 1, "an entry the search would not find does not rerun the ask"
    assert handled is not None
    assert "no conflict" in handled.decision.rationale, "the decision stood, on the same read"


async def test_a_surface_that_keeps_changing_is_recorded_instead_of_asked_again() -> None:
    # A24: every ask is answered on a surface that has changed again, so every commit is refused.
    # The bound is ``RERUNS``; past it the wake records what happened. Rerunning would be endless,
    # and the bare assert this replaced told the owner nothing at all.
    built = await _build(
        {DECIDE: _decide("Nothing to change on e1.")}, _entry("e1", FRIDAY), times=-1
    )

    handled = await _run(built)

    assert built.agent.asked == RERUNS, "the reruns are bounded"
    assert handled is not None, "a wake that never read a still surface still commits a record"
    assert handled.decision.commands == (), "nothing was published"
    assert "kept changing" in handled.decision.rationale
    assert "nothing was published" in handled.decision.rationale
    assert [item.kind for item in handled.decision.basis][-1] == "surface"
    assert await built.state.list(SPACE, prefix="surface/wake/") == [], "consumed, not re-asked"

    page = await built.ledger.read(SPACE, after=0, limit=100)
    failures = [item for item in page if item.message.type == PPMA_TRIGGER_FAILED]
    assert failures == [], "nothing failed: the surface was never still, so no failure event"


async def test_one_change_costs_one_extra_ask_and_no_terminal_record() -> None:
    # The ordinary case stays cheap and quiet: one rerun is enough once the surface is still.
    built = await _build(
        {DECIDE: _decide("Nothing to change on e1.")}, _entry("e1", FRIDAY), times=1
    )

    handled = await _run(built)

    assert built.agent.asked == 2, "one rerun, not the whole bound"
    assert handled is not None
    assert "kept changing" not in handled.decision.rationale
    assert handled.decision.commands == ()
