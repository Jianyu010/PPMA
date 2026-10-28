"""#859: app events prepare outside the ingest lock, then one jurisdiction per burst.

The concurrency is the point, so these tests drive the real Core (no Runtime) with concurrent
``handle`` calls over a fake agent that can hold chosen asks back: each test decides when an
event becomes ready and what was asked while another was still preparing. What they pin, in
order: the ordering (a later event is never judged before an earlier one of the space), the
no-double-handling (an event taken by a burst is handled once, by one decision) and the restart
recovery (every member of a committed burst is settled in the same commit). A burst ask that
fails for good falls back to today's one-event path per member; gate noise never joins a burst;
a user event queued during a burst still takes the lock first and never joins one.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core import effects
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.facade import EpistemicCore
from ppma.core.ingestor import progress as ingest_progress
from ppma.core.triggers import (
    BACKGROUND,
    INTERACTIVE,
    SURFACE_TRIGGER_PREFIXES,
    EventTrigger,
    SurfaceChangedTrigger,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.fake import block_value as _block_value
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import StateRecord
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
SPACE = "space1"

GATE = {
    "verdict": "digest",
    "categories": ["fact"],
    "reason": "a logged meal",
}
NOISE = {"verdict": "noise", "categories": [], "reason": "a routine reading"}
EXTRACT = {
    "records": [{"category": "fact", "text": "Lunch of 1200 kcal", "data": {}, "asserted": False}],
    "other_categories": [],
}
JURISDICTION = {
    "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 0.7}, "reason": "new"}],
    "deviations": [],
}
INTAKE = {
    "records": [{"category": "fact", "text": "I liked the run", "data": {}, "asserted": False}],
    "other_categories": [],
    "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 0.7}, "reason": "new"}],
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


def _block(request: AskRequest, label: str) -> Any:
    """A parsed JSON context block of ``request`` (never ``None`` in these tests)."""
    value = _block_value(request, label)
    assert value is not None
    return value


def burst_answer(count: int) -> dict[str, Any]:
    """One ``ingest.burst_jurisdiction`` answer: every record observed, nothing unplaced."""
    return {
        "apply": [
            {"verb": "observe", "args": {"record": index, "confidence": 0.7}, "reason": "new"}
            for index in range(count)
        ],
        "deviations": [],
        "unplaced": [],
    }


def meal(index: int, *, app: str = "diet") -> Message:
    return Message(
        id=f"01J0000000000000000000EV{index:02d}",
        kind=Kind.EVENT,
        type=f"{app}.meal_logged",
        space=SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=NOW,
        payload={"kcal": 1200, "meal": "lunch"},
    )


def user_words() -> Message:
    return Message(
        id="01J0000000000000000000ME01",
        kind=Kind.EVENT,
        type="user.correction",
        space=SPACE,
        source=Source(app="diet", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"text": "That was not lunch"},
    )


class Waiting(FakeAgent):
    """A fake agent that holds chosen asks back until their release is set (#859 tests).

    ``releases`` maps ``(task, event_id)`` to the ``asyncio.Event`` that lets the ask through:
    a gate's or extract's event id is read from its ``EVENT`` block, a burst jurisdiction's from
    each item of its ``EVENTS`` block. Every arrival lands in ``arrived``, so a test can wait
    until an event has reached a stage without answering it yet.
    """

    def __init__(
        self,
        script: Mapping[str, Any] | None = None,
        *,
        releases: Mapping[tuple[str, str], asyncio.Event] | None = None,
    ) -> None:
        super().__init__(script, clock=lambda: NOW)
        self._releases = dict(releases or {})
        self.arrived: set[tuple[str, str]] = set()

    async def ask(self, request: AskRequest) -> AskAnswer:
        for key in self._keys(request):
            self.arrived.add(key)
            release = self._releases.get(key)
            if release is not None:
                await release.wait()
        return await super().ask(request)

    @staticmethod
    def _keys(request: AskRequest) -> tuple[tuple[str, str], ...]:
        if request.task in ("ingest.gate", "ingest.extract"):
            event = _block(request, "EVENT")
            if isinstance(event, Mapping) and isinstance(event.get("id"), str):
                return ((request.task, str(event["id"])),)
            return ()
        if request.task == "ingest.burst_jurisdiction":
            events = _block(request, "EVENTS")
            if isinstance(events, list):
                return tuple(
                    (request.task, str(item["id"]))
                    for item in events
                    if isinstance(item, Mapping) and isinstance(item.get("id"), str)
                )
        return ()


@dataclass
class Built:
    """A real Core over in-memory stores, plus handles on what it wrote."""

    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    committer: Committer
    agent: Waiting


def _core(built: Built) -> EpistemicCore:
    return wire_core(
        built.committer,
        built.state,
        built.ledger,
        built.agent,
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=new_ulid,
    ).core


async def _build(agent: Waiting) -> Built:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    built = Built(
        core=wire_core(
            committer,
            state,
            ledger,
            agent,
            calibrator=FixedCalibrator(),
            clock=lambda: NOW,
            ids=new_ulid,
        ).core,
        ledger=ledger,
        state=state,
        committer=committer,
        agent=agent,
    )
    return built


async def _handle(built: Built, message: Message, *, urgent: bool = False) -> Handled:
    ingested = await built.core.ingest(message)
    profile = INTERACTIVE if urgent else BACKGROUND
    return await built.core.handle(EventTrigger(SPACE, ingested.entry.seq, message), profile)


def _tasks_of(built: Built) -> list[str]:
    return [request.task for request in built.agent.requests]


async def _records(built: Built, prefix: str) -> list[StateRecord]:
    return list(await built.state.list(SPACE, prefix=prefix))


async def _until(built: Built, keys: set[tuple[str, str]]) -> None:
    """Wait until every ``(task, event_id)`` ask has reached the agent (still held or not)."""
    for _ in range(500):
        if keys <= built.agent.arrived:
            return
        await asyncio.sleep(0.01)
    missing = sorted(keys - built.agent.arrived)
    raise AssertionError(f"asks never arrived: {missing}")


async def _triggers_of(built: Built) -> dict[str, list[str]]:
    """The decision ids naming each trigger: an event is handled once its id is among them."""
    found: dict[str, list[str]] = {}
    for record in await _records(built, "decisions/"):
        found.setdefault(str(record.value.get("trigger")), []).append(
            record.key.removeprefix("decisions/")
        )
    return found


async def _burst_of_three(script: Mapping[str, Any]) -> tuple[Built, list[Message], list[Handled]]:
    """Three app events handled concurrently, their extracts held and released highest-seq
    first, so the three prepares finish in that order and the lowest-seq event's call gathers
    every ready member into one burst."""
    events = [meal(1), meal(2), meal(3)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    built = await _build(Waiting(script, releases=releases))
    entries = [await built.core.ingest(message) for message in events]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip(events, entries, strict=True)
    ]
    await _until(built, {("ingest.extract", message.id) for message in events})
    for message in reversed(events):
        releases[("ingest.extract", message.id)].set()
    handled = list(await asyncio.gather(*tasks))
    return built, events, handled


# ------------------------------------------------------- one ask, one commit, one decision


async def test_three_events_posted_together_take_one_burst_jurisdiction_ask() -> None:
    built, events, handled = await _burst_of_three(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst_answer(3),
            "command.decide": SILENT,
        }
    )

    assert _tasks_of(built).count("ingest.burst_jurisdiction") == 1
    assert _tasks_of(built).count("ingest.jurisdiction") == 0, "no member was judged alone"
    (asked,) = [
        request for request in built.agent.requests if request.task == "ingest.burst_jurisdiction"
    ]
    events_block = _block(asked, "EVENTS")
    assert [item["id"] for item in events_block] == [message.id for message in events]
    records_block = _block(asked, "RECORDS")
    assert [item["event_id"] for item in records_block] == [message.id for message in events]
    assert [item["index"] for item in records_block] == [0, 1, 2]

    # Never handled twice: one decision names each event, and every handle shares it.
    triggers = await _triggers_of(built)
    for message in events:
        assert len(triggers.get(message.id, [])) == 1, message.id
    (first_decision,) = {item.decision.decision_id for item in handled}
    for message in events[1:]:
        (decision_id,) = triggers[message.id]
        record = await built.state.get(SPACE, f"decisions/{decision_id}")
        assert record is not None
        assert record.value["rationale"] == f"taken in with burst {first_decision}"
        assert record.value["trigger"] == message.id

    # One Commander wake for the whole burst, and it runs once.
    wakes = await _records(built, "surface/wake/")
    assert len(wakes) == 1
    assert wakes[0].value["events"] == [message.id for message in events]
    changed = tuple(
        delta.key
        for delta in handled[0].decision.deltas
        if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
    )
    wake = await built.core.handle(
        SurfaceChangedTrigger(SPACE, changed, NOW, handled[0].applied.version, (events[0].id,)),
        BACKGROUND,
    )
    assert wake is not None
    assert _tasks_of(built).count("command.decide") == 1
    assert await _records(built, "surface/wake/") == [], "the one wake record is consumed"


# ------------------------------------------------------- ordering


async def test_a_ready_event_waits_for_an_earlier_one_still_preparing() -> None:
    """Event 2 is ready while event 1 still prepares: nothing judges 2 first — no jurisdiction
    ask of any kind happens until 1 is ready, and one burst then judges both, in seq order."""
    first, second = meal(1), meal(2)
    releases = {("ingest.extract", first.id): asyncio.Event()}
    built = await _build(
        Waiting(
            {
                "ingest.gate": GATE,
                "ingest.extract": EXTRACT,
                "ingest.burst_jurisdiction": burst_answer(2),
                "command.decide": SILENT,
            },
            releases=releases,
        )
    )
    entries = [await built.core.ingest(message) for message in (first, second)]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip((first, second), entries, strict=True)
    ]
    await _until(built, {("ingest.extract", second.id)})
    await asyncio.sleep(0)  # the ready event's gather runs and blocks on the earlier one
    assert "ingest.jurisdiction" not in _tasks_of(built)
    assert "ingest.burst_jurisdiction" not in _tasks_of(built)

    releases[("ingest.extract", first.id)].set()
    await asyncio.gather(*tasks)

    (asked,) = [
        request for request in built.agent.requests if request.task == "ingest.burst_jurisdiction"
    ]
    assert [item["id"] for item in _block(asked, "EVENTS")] == [first.id, second.id]
    triggers = await _triggers_of(built)
    assert len(triggers[first.id]) == 1
    assert len(triggers[second.id]) == 1


# ------------------------------------------------------- failures


async def test_a_burst_ask_that_fails_for_good_judges_each_member_alone() -> None:
    """The burst answer breaks its shape: each member is judged alone, in seq order, each with
    its own commit — today's path under the same lock hold."""
    built, events, handled = await _burst_of_three(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": PermanentInferenceError("the answer broke its shape"),
            "ingest.jurisdiction": JURISDICTION,
            "command.decide": SILENT,
        }
    )

    assert _tasks_of(built).count("ingest.burst_jurisdiction") == 1
    solo = [request for request in built.agent.requests if request.task == "ingest.jurisdiction"]
    asked_ids = []
    for request in solo:
        event = _block(request, "EVENT")
        assert isinstance(event, Mapping)
        asked_ids.append(str(event.get("id")))
    assert asked_ids == [message.id for message in events], "members are judged in seq order"
    triggers = await _triggers_of(built)
    for message in events:
        assert len(triggers.get(message.id, [])) == 1, message.id
    assert len({item.decision.decision_id for item in handled}) == 3


async def test_gate_noise_is_committed_alone_and_never_joins_a_burst() -> None:
    first, second = meal(1), meal(2)

    def gate(request: AskRequest) -> Mapping[str, Any]:
        event = _block(request, "EVENT")
        noisy = isinstance(event, Mapping) and event.get("id") == first.id
        return NOISE if noisy else GATE

    releases = {("ingest.gate", first.id): asyncio.Event()}
    built = await _build(
        Waiting(
            {
                "ingest.gate": gate,
                "ingest.extract": EXTRACT,
                "ingest.jurisdiction": JURISDICTION,
                "command.decide": SILENT,
            },
            releases=releases,
        )
    )
    entries = [await built.core.ingest(message) for message in (first, second)]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip((first, second), entries, strict=True)
    ]
    await _until(built, {("ingest.extract", second.id)})
    await asyncio.sleep(0)
    assert "ingest.jurisdiction" not in _tasks_of(built), "the later event waits too"

    releases[("ingest.gate", first.id)].set()
    (noise, _) = await asyncio.gather(*tasks)

    assert "ingest.burst_jurisdiction" not in _tasks_of(built), "noise never joins a burst"
    assert noise.decision.deltas, "the noise event is committed on its own"
    assert "noise: a routine reading" in noise.decision.rationale
    solo = [request for request in built.agent.requests if request.task == "ingest.jurisdiction"]
    assert len(solo) == 1
    event = _block(solo[0], "EVENT")
    assert isinstance(event, Mapping)
    assert event.get("id") == second.id, "the digesting event was judged alone"
    triggers = await _triggers_of(built)
    assert len(triggers[first.id]) == 1
    assert len(triggers[second.id]) == 1


# ------------------------------------------------------- urgent work goes first


async def test_a_user_event_queued_during_a_burst_takes_the_lock_first() -> None:
    """While a burst's jurisdiction ask holds the ingest lock, a later app event and a user
    event queue on it: the user event (urgent) is let in first, and it never joins a burst."""
    first, second, third = meal(1), meal(2), meal(3)
    burst_release = asyncio.Event()
    releases = {
        ("ingest.extract", first.id): asyncio.Event(),
        ("ingest.burst_jurisdiction", first.id): burst_release,
    }
    built = await _build(
        Waiting(
            {
                "ingest.gate": GATE,
                "ingest.extract": EXTRACT,
                "ingest.burst_jurisdiction": burst_answer(2),
                "ingest.jurisdiction": JURISDICTION,
                "ingest.intake": INTAKE,
                "command.decide": SILENT,
            },
            releases=releases,
        )
    )
    entries = [await built.core.ingest(message) for message in (first, second)]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip((first, second), entries, strict=True)
    ]
    await _until(built, {("ingest.extract", second.id)})
    releases[("ingest.extract", first.id)].set()  # the burst [first, second] forms and blocks
    await _until(built, {("ingest.burst_jurisdiction", first.id)})

    # The later app event readies and queues behind the holder; the user event queues urgent.
    later = asyncio.create_task(_handle(built, third))
    urgent = asyncio.create_task(_handle(built, user_words(), urgent=True))
    await _until(built, {("ingest.extract", third.id)})
    await asyncio.sleep(0)

    burst_release.set()
    await asyncio.gather(*tasks, later, urgent)

    (asked,) = [
        request for request in built.agent.requests if request.task == "ingest.burst_jurisdiction"
    ]
    assert [item["id"] for item in _block(asked, "EVENTS")] == [first.id, second.id]
    order = _tasks_of(built)
    assert order.index("ingest.intake") > order.index("ingest.burst_jurisdiction")
    assert order.index("ingest.jurisdiction") > order.index("ingest.intake"), (
        "the queued user event was let in before the queued background one"
    )
    assert order.count("ingest.intake") == 1, "the user event kept its own one-ask intake"


# ------------------------------------------------------- what a restart owes


async def test_a_restart_owes_no_member_of_a_committed_burst() -> None:
    built, events, handled = await _burst_of_three(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst_answer(3),
            "command.decide": SILENT,
        }
    )
    assert len({item.decision.decision_id for item in handled}) == 1

    for message in events:
        record = await built.state.get(SPACE, ingest_progress.progress_key(message.id))
        assert record is not None, "every member leaves a durable progress record"
        progress = ingest_progress.parse(record.value)
        assert progress is not None
        assert progress.ingestion is not None
        assert progress.ingestion.status == ingest_progress.COMMITTED

    restarted = Built(
        core=_core(built),
        ledger=built.ledger,
        state=built.state,
        committer=built.committer,
        agent=built.agent,
    )
    await restarted.core.start()
    assert await restarted.core.unhandled(SPACE) == [], "no member is owed its intake again"
    assert await restarted.core.owed_continuations(SPACE) == []


# ------------------------------------------------------- review fixes (F2, F3, F5)

SCRIPT = {
    "ingest.gate": GATE,
    "ingest.extract": EXTRACT,
    "ingest.burst_jurisdiction": burst_answer(3),
    "ingest.jurisdiction": JURISDICTION,
    "command.decide": SILENT,
}


async def test_only_the_holder_hands_the_runtime_the_burst_surface_change() -> None:
    """Review F5: every member but the holder returns a quiet NOOP, so the Runtime queues the
    burst's surface change once instead of once per member."""
    _built, _events, handled = await _burst_of_three(SCRIPT)

    loud = [
        item
        for item in handled
        if any(delta.key.startswith(SURFACE_TRIGGER_PREFIXES) for delta in item.decision.deltas)
    ]
    assert len(loud) == 1
    quiet = [item for item in handled if item is not loud[0]]
    assert all(item.decision.kind.value == "noop" for item in quiet)
    assert {item.decision.decision_id for item in handled} == {loud[0].decision.decision_id}


async def test_a_hook_failing_after_the_commit_never_judges_a_member_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F2: members are settled once the commit is in, so a post-entry hook that fails
    fails only the holder's call, and no member is judged or committed a second time."""
    events = [meal(1), meal(2), meal(3)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    built = await _build(Waiting(SCRIPT, releases=releases))
    real = built.core._events.after_entries
    failed: list[str] = []

    async def failing_once(space: str, handled: Handled, *, trigger: str) -> Handled:
        if not failed:
            failed.append(trigger)
            raise RuntimeError("storage hiccup after the commit")
        return await real(space, handled, trigger=trigger)

    monkeypatch.setattr(built.core._events, "after_entries", failing_once)
    entries = [await built.core.ingest(message) for message in events]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip(events, entries, strict=True)
    ]
    await _until(built, {("ingest.extract", message.id) for message in events})
    for message in reversed(events):
        releases[("ingest.extract", message.id)].set()
    results = await asyncio.gather(*tasks, return_exceptions=True)

    assert failed, "the hook failed once"
    assert sum(isinstance(item, RuntimeError) for item in results) == 1, "only the holder's call"
    assert _tasks_of(built).count("ingest.burst_jurisdiction") == 1
    assert _tasks_of(built).count("ingest.jurisdiction") == 0
    triggers = await _triggers_of(built)
    for message in events:
        assert len(triggers.get(message.id, [])) == 1, message.id
    # Review F6: the holder's own entry left the registry too, failure or not.
    assert built.core._bursts._spaces.get(SPACE, {}) == {}


async def test_an_earlier_event_holds_later_ones_back_from_registration_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F3: an event counts as preparing from the moment its call starts, so a later event
    is not judged while the earlier one is still in its pre-prepare checks."""
    first, second = meal(1), meal(2)
    built = await _build(Waiting({**SCRIPT, "ingest.burst_jurisdiction": burst_answer(2)}))
    gate = asyncio.Event()
    real_get = built.state.get

    async def slow_get(space: str, key: str) -> StateRecord | None:
        if key == ingest_progress.progress_key(first.id):
            await gate.wait()
        return await real_get(space, key)

    monkeypatch.setattr(built.state, "get", slow_get)
    entries = [await built.core.ingest(message) for message in (first, second)]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip((first, second), entries, strict=True)
    ]
    await _until(built, {("ingest.extract", second.id)})
    for _ in range(20):
        await asyncio.sleep(0)
    assert "ingest.jurisdiction" not in _tasks_of(built), "the later event was not judged first"
    assert "ingest.burst_jurisdiction" not in _tasks_of(built)

    gate.set()
    await asyncio.gather(*tasks)
    triggers = await _triggers_of(built)
    assert len(triggers[first.id]) == 1
    assert len(triggers[second.id]) == 1


async def test_a_hook_failing_in_the_one_by_one_fallback_never_judges_a_member_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F2 (fallback): the burst ask fails for good, each member is judged alone, and the
    first member's post-entry hook fails after its commit: that member is not judged again."""
    events = [meal(1), meal(2), meal(3)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    script = {**SCRIPT, "ingest.burst_jurisdiction": PermanentInferenceError("broke its shape")}
    built = await _build(Waiting(script, releases=releases))
    real = built.core._events.after_entries
    failed: list[str] = []

    async def failing_once(space: str, handled: Handled, *, trigger: str) -> Handled:
        # The second member's hook fails after its commit: it must not be judged again.
        if trigger == events[1].id and not failed:
            failed.append(trigger)
            raise RuntimeError("storage hiccup after the commit")
        return await real(space, handled, trigger=trigger)

    monkeypatch.setattr(built.core._events, "after_entries", failing_once)
    entries = [await built.core.ingest(message) for message in events]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip(events, entries, strict=True)
    ]
    await _until(built, {("ingest.extract", message.id) for message in events})
    for message in reversed(events):
        releases[("ingest.extract", message.id)].set()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert failed == [events[1].id]
    asked = [
        str(_block(request, "EVENT").get("id"))
        for request in built.agent.requests
        if request.task == "ingest.jurisdiction"
    ]
    assert sorted(asked) == sorted(message.id for message in events), "each judged exactly once"
    triggers = await _triggers_of(built)
    for message in events:
        assert len(triggers.get(message.id, [])) == 1, message.id
    assert built.core._bursts._spaces.get(SPACE, {}) == {}


async def test_an_event_on_todays_path_holds_later_ones_back_until_it_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F7: an event that takes today's locked path stays registered until its commit is
    in. Here the later event is already queued at the lock when the earlier one (which looks
    checkpointed, so takes today's path) arrives: the later one must still wait for it."""
    first, second = meal(1), meal(2)
    built = await _build(Waiting({**SCRIPT, "ingest.burst_jurisdiction": burst_answer(1)}))
    events_ = built.core._events
    judged_before_first: list[int] = []
    real_ingest = events_.ingest

    async def today(space: str, message: Message, *, reread: bool = False) -> Handled:
        judged_before_first.append(_tasks_of(built).count("ingest.jurisdiction"))
        return await real_ingest(space, message, reread=reread)

    real_get = built.state.get

    async def checkpointed(space: str, key: str) -> StateRecord | None:
        if key == ingest_progress.progress_key(first.id):
            return _fake_progress(space, key)
        return await real_get(space, key)

    monkeypatch.setattr(events_, "ingest", today)
    monkeypatch.setattr(built.state, "get", checkpointed)
    entries = {message.id: await built.core.ingest(message) for message in (first, second)}

    def start(message: Message) -> asyncio.Task[Handled]:
        trigger = EventTrigger(SPACE, entries[message.id].entry.seq, message)
        return asyncio.create_task(built.core.handle(trigger, BACKGROUND))

    async with built.core._ingest_lock(SPACE).hold():
        later = start(second)
        await _until(built, {("ingest.extract", second.id)})
        for _ in range(20):
            await asyncio.sleep(0)  # the later event is ready and queued at the lock
        earlier = start(first)
        for _ in range(20):
            await asyncio.sleep(0)  # the earlier one registered and queued behind it
    await asyncio.gather(later, earlier)

    assert judged_before_first == [0], "no jurisdiction ran before the earlier event's commit"
    assert _tasks_of(built).count("ingest.jurisdiction") == 1


def _fake_progress(space: str, key: str) -> StateRecord:
    """A committed progress record for ``key``: the event reads as already checkpointed."""
    from ppma.storage.ports.read import CommitProvenance

    progress = ingest_progress.IngestProgress(
        event_id=key.rsplit("/", 1)[-1],
        at=NOW,
        ingestion=ingest_progress.Ingestion(status=ingest_progress.COMMITTED),
    )
    return StateRecord(
        space=space,
        key=key,
        value=progress.model_dump(mode="json"),
        version=1,
        updated_at=NOW,
        provenance=CommitProvenance(
            actor="test", trigger="test", decision_id=None, basis=(), at=NOW
        ),
    )


async def test_the_fallback_still_judges_the_holder_when_an_earlier_member_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F8: the holder is the highest-seq member; the burst ask fails for good, and in the
    one-by-one fallback the first member's commit fails. The holder's own event is still judged,
    and the failed member goes back to handle itself."""
    events = [meal(1), meal(2), meal(3)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    script = {**SCRIPT, "ingest.burst_jurisdiction": PermanentInferenceError("broke its shape")}
    built = await _build(Waiting(script, releases=releases))
    events_ = built.core._events
    real_commit = events_._commit_one
    failed: list[str] = []

    async def failing_once(space: str, member: Any) -> Handled:
        if member.event_id == events[0].id and not failed:
            failed.append(member.event_id)
            raise RuntimeError("storage hiccup on the first member's commit")
        return await real_commit(space, member)

    monkeypatch.setattr(events_, "_commit_one", failing_once)
    entries = {message.id: await built.core.ingest(message) for message in events}

    def start(message: Message) -> asyncio.Task[Handled]:
        trigger = EventTrigger(SPACE, entries[message.id].entry.seq, message)
        return asyncio.create_task(built.core.handle(trigger, BACKGROUND))

    tasks = [start(message) for message in events]
    await _until(built, {("ingest.extract", message.id) for message in events})
    async with built.core._ingest_lock(SPACE).hold():
        # Ready in the order 3, 1, 2 while the lock is held: event 3 queues at it first and
        # becomes the holder of a burst whose first member is event 1.
        for message in (events[2], events[0], events[1]):
            releases[("ingest.extract", message.id)].set()
            for _ in range(20):
                await asyncio.sleep(0)
    results = await asyncio.gather(*tasks, return_exceptions=True)

    assert failed == [events[0].id]
    assert not [item for item in results if isinstance(item, BaseException)], results
    triggers = await _triggers_of(built)
    for message in events:
        assert len(triggers.get(message.id, [])) == 1, message.id
    assert built.core._bursts._spaces.get(SPACE, {}) == {}


async def test_a_failed_stream_read_before_the_burst_commit_releases_the_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#603 review F8: the burst's stream-record read fails before its commit; the holder's call
    raises, and the other members are released to handle themselves instead of hanging."""
    from ppma.core.facade import events as events_module
    from ppma.core.facade.streams import newer_stream_deltas as real

    calls = 0

    async def fails_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("disk I/O error")
        return await real(*args, **kwargs)

    monkeypatch.setattr(events_module, "newer_stream_deltas", fails_once)
    events = [meal(1), meal(2), meal(3)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    built = await _build(
        Waiting(
            {
                "ingest.gate": GATE,
                "ingest.extract": EXTRACT,
                "ingest.burst_jurisdiction": burst_answer(2),
                "ingest.jurisdiction": JURISDICTION,
                "command.decide": SILENT,
            },
            releases=releases,
        )
    )
    entries = [await built.core.ingest(message) for message in events]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip(events, entries, strict=True)
    ]
    await _until(built, {("ingest.extract", message.id) for message in events})
    for message in reversed(events):
        releases[("ingest.extract", message.id)].set()
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=10)
    assert sum(isinstance(result, OSError) for result in results) == 1
    assert sum(isinstance(result, Handled) for result in results) == 2


# ------------------------------------------------- the burst's own app reports


def block_event(index: int) -> Message:
    """An app event naming the item it reports, in the shape ``item_of`` reads."""
    return Message(
        id=f"01J0000000000000000000BK{index:02d}",
        kind=Kind.EVENT,
        type="notes.block_created",
        space=SPACE,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=NOW + timedelta(seconds=index),
        payload={"id": f"blk-{index}", "title": "deadline?"},
    )


async def _seed_effect(built: Built, command_id: str, item_id: str) -> None:
    """Write the effect record a mission's command left before the app reports on it."""
    effect = effects.Effect(
        command_id=command_id,
        target="notes",
        type="notes.block_created",
        issued_at=NOW,
        window_ends_at=NOW + effects.EFFECT_WINDOW,
        item_ids=(item_id,),
    )
    await built.committer.apply(
        SPACE,
        ActivationDecision(
            decision_id=new_ulid(),
            kind=DecisionKind.UPDATE_STATE,
            rationale=f"seed the effect {command_id}",
            deltas=(effects.record(effect),),
        ),
        trigger="seed-effect",
    )


async def test_a_burst_answers_every_members_effect_not_only_the_first() -> None:
    """#1821 F1: one commit carries each member's app report, so each effect gets its verdict.

    The burst commits both events in one decision. Reading only the first member's message would
    leave the second effect unconfirmed even though the app named its item in the same commit.
    """
    events = [block_event(1), block_event(2)]
    releases = {("ingest.extract", message.id): asyncio.Event() for message in events}
    built = await _build(
        Waiting(
            {
                "ingest.gate": GATE,
                "ingest.extract": EXTRACT,
                "ingest.burst_jurisdiction": burst_answer(2),
                "command.decide": SILENT,
            },
            releases=releases,
        )
    )
    await _seed_effect(built, "c1", "blk-1")
    await _seed_effect(built, "c2", "blk-2")
    entries = [await built.core.ingest(message) for message in events]
    tasks = [
        asyncio.create_task(
            built.core.handle(EventTrigger(SPACE, entry.entry.seq, message), BACKGROUND)
        )
        for message, entry in zip(events, entries, strict=True)
    ]
    await _until(built, {("ingest.extract", message.id) for message in events})
    for message in reversed(events):
        releases[("ingest.extract", message.id)].set()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)

    for command_id, event in zip(("c1", "c2"), events, strict=True):
        record = await built.state.get(SPACE, effects.effect_key(command_id))
        assert record is not None, command_id
        effect = effects.parse(record)
        assert effect.verdict == effects.CONFIRMED, command_id
        assert [item.event_id for item in effect.evidence] == [event.id], command_id
