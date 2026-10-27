"""Tests for ``ppma.core.views`` — the read-only renderers behind the API snapshot reads.

Each test writes state through ``Committer`` (or the store) and reads it back through ``Views``
over the shared in-memory state store: ``about_me`` is the external surface and never shows a
replica, ``explain`` reads the decision (and the skeleton when a node exists), dispatches and
manifests round-trip, and unknown views, dispatches, decisions and manifests are ``None``.
"""

import asyncio
import itertools
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from ppma.core import records
from ppma.core.commander import held as held_missions
from ppma.core.commander.work import WorkRecord
from ppma.core.commit import Committer
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    DecisionKind,
    DispatchRequest,
)
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import Claim, Entry, Evidence, Lifecycle, Origin, Tier, Times
from ppma.core.views import WAKE_PREFIX, Views
from ppma.hyper_agent.ports.harness import Budget
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView
from ppma_contracts.explain import Explanation
from ppma_contracts.held_missions import HeldMissionsResponse
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.memory import MemoryView, StatementOrigin
from tests.api import helpers
from tests.core.surface.helpers import T0, at

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
_SPACE = "space1"
_DISPATCH_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M1"
_DISPATCH_DECISION_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M4"
_EXPLAIN_DECISION_ID = "01J9Q0GRYV4F8E6PXZB6H0X9M7"


def _fixed_clock() -> datetime:
    return _NOW


class _MutableClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _ids() -> Callable[[], str]:
    counter = itertools.count()

    def generate() -> str:
        return f"01J{next(counter):023d}"

    return generate


def _views() -> tuple[Views, Committer]:
    ledger = InMemoryEventLedger(clock=_fixed_clock)
    state = InMemoryStateStore(clock=_fixed_clock)
    committer = Committer(ledger, state, clock=_fixed_clock, ids=_ids())
    return Views(state), committer


def _start_dispatch_decision() -> ActivationDecision:
    return ActivationDecision(
        decision_id=_DISPATCH_DECISION_ID,
        kind=DecisionKind.DISPATCH,
        rationale="explore",
        basis=(BasisRef(kind="event", ref="m4"),),
        dispatch=DispatchRequest(
            title="Explore idea",
            goal="Survey prior work",
            completion_criteria=("brief",),
            context=(),
            budget=Budget(max_wall_seconds=600),
        ),
    )


def test_dispatch_round_trips_with_created_at_equal_to_updated_at() -> None:
    async def scenario() -> DispatchView | None:
        views, committer = _views()
        await committer.apply(
            _SPACE,
            _start_dispatch_decision(),
            trigger="m4",
            dispatch_id=_DISPATCH_ID,
            requested_by="notes",
        )
        return await views.dispatch(_SPACE, _DISPATCH_ID)

    dispatch = asyncio.run(scenario())
    assert dispatch is not None
    assert dispatch.dispatch_id == _DISPATCH_ID
    assert dispatch.status is DispatchStatus.QUEUED
    assert dispatch.title == "Explore idea"
    assert dispatch.created_at == _NOW
    assert dispatch.updated_at == _NOW
    assert dispatch.decision_id == _DISPATCH_DECISION_ID
    assert dispatch.correlation_id is None
    assert dispatch.progress is None


def test_dispatches_lists_all_dispatches() -> None:
    async def scenario() -> DispatchList:
        views, committer = _views()
        await committer.apply(
            _SPACE,
            _start_dispatch_decision(),
            trigger="m4",
            dispatch_id=_DISPATCH_ID,
            requested_by="notes",
        )
        return await views.dispatches(_SPACE)

    result = asyncio.run(scenario())
    assert [dispatch.dispatch_id for dispatch in result.dispatches] == [_DISPATCH_ID]


def test_dispatch_created_at_comes_from_stored_value() -> None:
    t0 = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 10, 9, 13, 0, 0, tzinfo=UTC)

    async def scenario() -> DispatchView | None:
        clock = _MutableClock(t0)
        ledger = InMemoryEventLedger(clock=clock)
        state = InMemoryStateStore(clock=clock)
        committer = Committer(ledger, state, clock=clock, ids=_ids())
        views = Views(state)
        await committer.apply(
            _SPACE,
            _start_dispatch_decision(),
            trigger="m4",
            dispatch_id=_DISPATCH_ID,
            requested_by="notes",
        )
        clock.now = t1
        await committer.update_dispatch(_SPACE, _DISPATCH_ID, status=DispatchStatus.RUNNING)
        return await views.dispatch(_SPACE, _DISPATCH_ID)

    dispatch = asyncio.run(scenario())
    assert dispatch is not None
    assert dispatch.created_at == t0
    assert dispatch.updated_at == t1


def test_dispatch_created_at_falls_back_to_updated_at_when_absent() -> None:
    async def scenario() -> DispatchView | None:
        state = InMemoryStateStore(clock=_fixed_clock)
        views = Views(state)
        await state.commit(
            _SPACE,
            [
                StateChange(
                    key=records.dispatch_key(_DISPATCH_ID),
                    value={
                        "title": "Explore idea",
                        "status": "queued",
                        "decision_id": _DISPATCH_DECISION_ID,
                        "requested_by": "notes",
                        "correlation_id": None,
                        "progress": None,
                        "summary": None,
                    },
                )
            ],
            CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
        )
        return await views.dispatch(_SPACE, _DISPATCH_ID)

    dispatch = asyncio.run(scenario())
    assert dispatch is not None
    assert dispatch.created_at == _NOW
    assert dispatch.updated_at == _NOW


def test_explanation_round_trips_rationale_and_basis() -> None:
    async def scenario() -> Explanation | None:
        views, committer = _views()
        decision = ActivationDecision(
            decision_id=_EXPLAIN_DECISION_ID,
            kind=DecisionKind.NOOP,
            rationale="because",
            basis=(BasisRef(kind="event", ref="m1", note="calendar"),),
        )
        await committer.apply(_SPACE, decision, trigger="m1")
        return await views.explanation(_SPACE, _EXPLAIN_DECISION_ID)

    explanation = asyncio.run(scenario())
    assert explanation is not None
    assert explanation.decision_id == _EXPLAIN_DECISION_ID
    assert explanation.rationale == "because"
    assert [(item.kind, item.ref, item.note) for item in explanation.basis] == [
        ("event", "m1", "calendar")
    ]


def test_manifest_round_trips_through_system_space() -> None:
    async def scenario() -> AppManifest | None:
        views, committer = _views()
        await committer.register_manifest(
            AppManifest(app="notes", version="1.0.0", display_name="Notes")
        )
        return await views.manifest("notes")

    manifest = asyncio.run(scenario())
    assert manifest is not None
    assert manifest.app == "notes"
    assert manifest.version == "1.0.0"
    assert manifest.display_name == "Notes"


def test_unknown_view_dispatch_decision_and_manifest_are_none() -> None:
    async def scenario() -> tuple[
        MemoryView | None, DispatchView | None, Explanation | None, AppManifest | None
    ]:
        views, committer = _views()
        await committer.mark_space(_SPACE)
        return (
            await views.memory_view(_SPACE, "project:missing"),
            await views.dispatch(_SPACE, "missing"),
            await views.explanation(_SPACE, "missing"),
            await views.manifest("missing"),
        )

    view, dispatch, explanation, manifest = asyncio.run(scenario())
    assert view is None
    assert dispatch is None
    assert explanation is None
    assert manifest is None


# ---------------------------------------------------------------- about_me: the external surface


def _entry(
    entry_id: str,
    text: str,
    *,
    origin: Origin = Origin.INFERRED,
    confidence: float = 0.8,
    retired: bool = False,
) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text=text),
        origin=origin,
        source_app="diet" if origin is Origin.APP else None,
        confidence=confidence,
        tier=Tier.SITUATION,
        until=at(24),
        lifecycle=Lifecycle(state="retired", reason="done") if retired else Lifecycle(),
        times=Times(first_seen=T0, last_seen=T0, last_changed=at(1)),
        evidence=(Evidence(event_id="ev1", at=T0, summary="secret replica"),),
    )


async def _write_entries(state: InMemoryStateStore, space: str, entries: list[Entry]) -> None:
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T0)
    await state.commit(
        space,
        [
            StateChange(key=f"surface/entries/{e.entry_id}", value=e.model_dump(mode="json"))
            for e in entries
        ],
        provenance,
    )


def test_about_me_is_the_external_surface() -> None:
    async def scenario() -> tuple[Views, InMemoryStateStore]:
        state = InMemoryStateStore()
        views = Views(state, PluginRegistry(state))
        await _write_entries(
            state,
            _SPACE,
            [
                _entry("e1", "Weight 78.4 kg", origin=Origin.APP, confidence=1.0),
                _entry("e2", "Prefers morning runs", origin=Origin.USER, confidence=1.0),
                _entry("e3", "Maybe tired", confidence=0.3),
                _entry("e4", "Old", retired=True),
            ],
        )
        return views, state

    views, state = asyncio.run(scenario())
    listed = asyncio.run(views.memory_views(_SPACE))
    assert [view.view for view in listed.views] == ["about_me"]
    view = asyncio.run(views.memory_view(_SPACE, "about_me"))
    assert view is not None
    assert view.version == asyncio.run(state.version(_SPACE))
    assert {s.id: (s.text, s.origin, s.editable) for s in view.statements} == {
        "e1": ("Weight 78.4 kg", StatementOrigin.APP, True),
        "e2": ("Prefers morning runs", StatementOrigin.USER, True),
    }
    assert "secret replica" not in view.model_dump_json()
    assert asyncio.run(views.memory_view(_SPACE, "project:x")) is None
    assert asyncio.run(views.memory_view("empty", "about_me")) is None
    assert list(asyncio.run(views.memory_views("empty")).views) == []


def test_explanation_degrades_without_a_skeleton_node() -> None:
    async def scenario() -> Views:
        state = InMemoryStateStore()
        provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T0)
        delta = records.decision_delta(
            _EXPLAIN_DECISION_ID,
            kind=DecisionKind.NOOP,
            rationale="nothing to do",
            basis=(BasisRef("event", "ev1"),),
            trigger="ev1",
        )
        await state.commit(_SPACE, [StateChange(key=delta.key, value=delta.value)], provenance)
        return Views(state)

    views = asyncio.run(scenario())
    explanation = asyncio.run(views.explanation(_SPACE, _EXPLAIN_DECISION_ID))
    assert explanation is not None
    assert explanation.rationale == "nothing to do"
    assert explanation.summary is None


def test_a_pending_wake_is_traced_to_its_event_once() -> None:
    """Review of #725 (F2): the feed polls ``decided_on``; a wake's trigger never changes, so its
    decision is read once, not on every poll."""

    async def run() -> tuple[set[str], list[str]]:
        state = InMemoryStateStore()
        at = datetime(2026, 10, 18, tzinfo=UTC)
        event, made = "req1", "d1"
        provenance = CommitProvenance(actor="t", trigger="t", decision_id=None, basis=(), at=at)
        await state.commit(
            "me",
            [
                StateChange(f"skeleton/nodes/{event}", {"node_id": event}),
                StateChange(records.decision_key(made), {"trigger": event}),
                StateChange(f"surface/wake/{made}", {"kinds": ["user_request"]}),
            ],
            provenance,
        )
        read: list[str] = []
        get = state.get

        async def counting(space: str, key: str) -> StateRecord | None:
            read.append(key)
            return await get(space, key)

        state.get = counting  # type: ignore[method-assign]  # count the reads, change nothing
        views = Views(state)
        done = set()
        for _ in range(3):
            done |= await views.decided_on("me", ["req1"])
        return done, read

    done, read = asyncio.run(run())
    assert done == set()  # its wake is still pending
    assert read.count("decisions/d1") == 1


def test_an_intake_commit_landing_between_the_reads_leaves_the_request_undone() -> None:
    """#1040: a node and its wake land in one commit, but ``decided_on`` read the wake records
    first and the node second, so a poll whose reads straddled that commit saw the node with no
    wake and called the request ``done`` before the Commander had even been asked. The nodes are
    read first: a node the poll saw was already committed when the poll read the wakes after it,
    so an absent wake means the Commander consumed it, never that it was not written yet."""

    async def run() -> set[str]:
        state = InMemoryStateStore()
        at = datetime(2026, 10, 21, tzinfo=UTC)
        event, made = "req1", "d1"
        provenance = CommitProvenance(actor="t", trigger="t", decision_id=None, basis=(), at=at)
        listed = state.list

        async def straddled(space: str, *, prefix: str = "") -> Sequence[StateRecord]:
            found = await listed(space, prefix=prefix)
            if prefix == WAKE_PREFIX:
                # The intake commit lands right after the poll read the wake records.
                await state.commit(
                    "me",
                    [
                        StateChange(f"skeleton/nodes/{event}", {"node_id": event}),
                        StateChange(records.decision_key(made), {"trigger": event}),
                        StateChange(f"surface/wake/{made}", {"kinds": ["user_request"]}),
                    ],
                    provenance,
                )
            return found

        state.list = straddled  # type: ignore[method-assign]  # land the commit between the reads
        done = await Views(state).decided_on("me", ["req1"])
        # The wake is pending now: the next poll, on the committed state, still says undone.
        plain = await Views(state).decided_on("me", ["req1"])
        return done | plain

    assert asyncio.run(run()) == set()


def test_the_latest_requests_are_read_back_from_near_the_head() -> None:
    """Review of #725 (F4): an install's ledger only grows; reading the newest requests back on a
    start reads back from the head, not the whole history."""

    async def run() -> tuple[list[str], list[int]]:
        ledger = InMemoryEventLedger()
        for n in range(3000):
            await ledger.append("me", helpers.event("me", "notes.page_saved", payload={"n": n}))
        asked = [
            helpers.event("me", "user.request", app="inbox", payload={"text": f"q{n}"})
            for n in range(3)
        ]
        for message in asked:
            await ledger.append("me", message)
        starts: list[int] = []
        read = ledger.read

        async def counting(space: str, *, after: int = 0, limit: int = 100) -> Any:
            starts.append(after)
            return await read(space, after=after, limit=limit)

        ledger.read = counting  # type: ignore[method-assign]  # count the reads, change nothing
        found = await Views(InMemoryStateStore(), ledger=ledger).recent_requests(
            "me", "inbox", limit=2
        )
        return [m.payload["text"] for m, _ in found], starts

    texts, starts = asyncio.run(run())
    assert texts == ["q1", "q2"]
    assert min(starts) > 0, "the first 2000+ events were never read"


def test_every_event_of_a_batch_waits_for_the_wake_its_intake_left() -> None:
    """#1040 review: a batch intake's decision names only its first event as ``trigger``, so the
    others read as done while the wake was still pending. The wake's ``events`` names them all."""

    async def run() -> set[str]:
        state = InMemoryStateStore()
        at = datetime(2026, 10, 21, tzinfo=UTC)
        provenance = CommitProvenance(actor="t", trigger="t", decision_id=None, basis=(), at=at)
        await state.commit(
            "me",
            [
                StateChange("skeleton/nodes/req1", {"node_id": "req1"}),
                StateChange("skeleton/nodes/req2", {"node_id": "req2"}),
                StateChange(records.decision_key("d1"), {"trigger": "req1"}),
                # The intake's own writer: the wake names every event its commit recorded.
                StateChange(
                    f"{WAKE_PREFIX}d1",
                    WakeNote(
                        kinds=("user_request",), refs=(), at=at, events=("req1", "req2")
                    ).model_dump(mode="json"),
                ),
            ],
            provenance,
        )
        return await Views(state).decided_on("me", ["req1", "req2"])

    assert asyncio.run(run()) == set()


def _waiting_store() -> tuple[InMemoryStateStore, list[StateChange], list[StateChange]]:
    """A space holding one mission, held on a question and on a read PPMA runs itself (#839)."""
    state = InMemoryStateStore(clock=_fixed_clock)
    manifest = AppManifest(
        app="health",
        version="1.0.0",
        display_name="Health",
        tools=[
            ToolDecl(
                name="health.project_weight",
                description="Read your latest weight.",
                input_schema={"type": "object", "properties": {}},
                effect=ToolEffect.NONE,
                reversible=True,
            )
        ],
    )
    ask = WorkRecord(
        kind="command",
        id="ask1",
        target="notes",
        type="ui.ask",
        title="ui.ask to notes",
        issued_at=_NOW,
        decision_id="d1",
        question="Which Saturday?",
    )
    read = WorkRecord(
        kind="command",
        id="cmd1",
        target="health",
        type="health.project_weight",
        title="health.project_weight to health",
        issued_at=_NOW,
        decision_id="d1",
    )
    held = held_missions.delta(
        "d1",
        goal="Plan recovery runs",
        title="Plan recovery runs",
        about=(),
        waiting_on=("ask1", "cmd1"),
        at=_NOW,
    )
    return (
        state,
        [StateChange(records.manifest_key("health"), manifest.model_dump(mode="json"))],
        [
            StateChange(ask.key, ask.model_dump(mode="json")),
            StateChange(read.key, read.model_dump(mode="json")),
            StateChange(held.key, held.value),
        ],
    )


def test_a_held_mission_tells_a_question_from_a_read_it_waits_on_itself() -> None:
    """The question is the owner's to answer; the read is named in the app's words (#839 F2)."""

    async def scenario() -> HeldMissionsResponse:
        state, system, changes = _waiting_store()
        provenance = CommitProvenance(actor="test", trigger="t", decision_id="d1", basis=(), at=T0)
        await state.commit(records.SYSTEM_SPACE, system, provenance)
        await state.commit(_SPACE, changes, provenance)
        return await Views(state).held_missions(_SPACE)

    response = asyncio.run(scenario())
    (mission,) = response.items
    ask, read = mission.waiting_on
    assert (ask.what, ask.answerable) == ("Which Saturday?", True)
    assert (read.what, read.answerable) == ("Read your latest weight.", False)
