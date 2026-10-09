"""Tests for ``ppma.epistemic.views`` — the read-only renderers behind the API snapshot reads.

Each test writes state through ``Committer`` and reads it back through ``Views`` over the shared
in-memory state store, proving the renderers return exactly what commit wrote (round-trip) and
return ``None`` for unknown views, dispatches, decisions and manifests.
"""

import asyncio
import itertools
from collections.abc import Callable
from datetime import UTC, datetime

from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.epistemic import records
from ppma.epistemic.commit import Committer
from ppma.epistemic.decisions import (
    ActivationDecision,
    BasisRef,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.epistemic.views import Views
from ppma.gateway.harness import Budget
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView
from ppma_contracts.explain import Explanation
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import MemoryView, MemoryViewList, StatementOrigin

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


def _statement_decision() -> ActivationDecision:
    return ActivationDecision(
        decision_id="d1",
        kind=DecisionKind.UPDATE_STATE,
        rationale="why",
        basis=(),
        deltas=(
            Delta(
                key="memory/about_me/statements/s1",
                value={
                    "text": "prefers mornings",
                    "origin": "user",
                    "confidence": 1.0,
                    "editable": True,
                },
            ),
        ),
    )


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


def test_memory_view_round_trips_what_commit_wrote() -> None:
    async def scenario() -> MemoryView | None:
        views, committer = _views()
        await committer.apply(_SPACE, _statement_decision(), trigger="m1")
        return await views.memory_view(_SPACE, "about_me")

    view = asyncio.run(scenario())
    assert view is not None
    assert view.view == "about_me"
    assert view.version == 1
    assert view.updated_at == _NOW
    assert len(view.statements) == 1
    statement = view.statements[0]
    assert statement.id == "s1"
    assert statement.text == "prefers mornings"
    assert statement.origin is StatementOrigin.USER
    assert statement.confidence == 1.0
    assert statement.editable is True
    assert statement.updated_at == _NOW


def test_memory_views_lists_views_with_meta_records() -> None:
    async def scenario() -> MemoryViewList:
        views, committer = _views()
        await committer.apply(_SPACE, _statement_decision(), trigger="m1")
        return await views.memory_views(_SPACE)

    result = asyncio.run(scenario())
    assert [summary.view for summary in result.views] == ["about_me"]
    assert result.views[0].version == 1
    assert result.views[0].title is None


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
        await committer.apply(_SPACE, _statement_decision(), trigger="m1")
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
