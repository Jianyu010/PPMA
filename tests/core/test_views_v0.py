"""``ViewsV0``: ``about_me`` renders the external surface; ``explain`` reads the skeleton."""

import asyncio
from collections.abc import Iterable

from ppma.core import records
from ppma.core.decisions import BasisRef, DecisionKind, Delta
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import Claim, Entry, Evidence, Lifecycle, Origin, Tier, Times
from ppma.core.views_v0 import ViewsV0
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.memory import StatementOrigin
from tests.core.surface.helpers import T0, at

SPACE = "s1"
DECISION = "01J0000000000000000000DC01"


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


async def _write(state: InMemoryStateStore, space: str, deltas: Iterable[Delta]) -> None:
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T0)
    await state.commit(space, [StateChange(key=d.key, value=d.value) for d in deltas], provenance)


def _entry_delta(entry: Entry) -> Delta:
    return Delta(f"surface/entries/{entry.entry_id}", entry.model_dump(mode="json"))


def test_about_me_is_the_external_surface() -> None:
    async def scenario() -> tuple[ViewsV0, InMemoryStateStore]:
        state = InMemoryStateStore()
        views = ViewsV0(state, PluginRegistry(state))
        await _write(
            state,
            SPACE,
            [
                _entry_delta(_entry("e1", "Weight 78.4 kg", origin=Origin.APP, confidence=1.0)),
                _entry_delta(
                    _entry("e2", "Prefers morning runs", origin=Origin.USER, confidence=1.0)
                ),
                _entry_delta(_entry("e3", "Maybe tired", confidence=0.3)),
                _entry_delta(_entry("e4", "Old", retired=True)),
            ],
        )
        return views, state

    views, state = asyncio.run(scenario())
    listed = asyncio.run(views.memory_views(SPACE))
    assert [view.view for view in listed.views] == ["about_me"]
    view = asyncio.run(views.memory_view(SPACE, "about_me"))
    assert view is not None
    assert view.version == asyncio.run(state.version(SPACE))
    assert {s.id: (s.text, s.origin, s.editable) for s in view.statements} == {
        "e1": ("Weight 78.4 kg", StatementOrigin.APP, False),
        "e2": ("Prefers morning runs", StatementOrigin.USER, False),
    }
    assert "secret replica" not in view.model_dump_json()
    assert asyncio.run(views.memory_view(SPACE, "project:x")) is None
    assert asyncio.run(views.memory_view("empty", "about_me")) is None
    assert list(asyncio.run(views.memory_views("empty")).views) == []


def test_explanation_reads_the_decision_and_degrades_without_a_node() -> None:
    async def scenario() -> ViewsV0:
        state = InMemoryStateStore()
        await _write(
            state,
            SPACE,
            [
                records.decision_delta(
                    DECISION,
                    kind=DecisionKind.NOOP,
                    rationale="nothing to do",
                    basis=(BasisRef("event", "ev1"),),
                    trigger="ev1",
                )
            ],
        )
        return ViewsV0(state, PluginRegistry(state))

    views = asyncio.run(scenario())
    explanation = asyncio.run(views.explanation(SPACE, DECISION))
    assert explanation is not None
    assert explanation.rationale == "nothing to do"
    assert explanation.summary is None
    assert asyncio.run(views.explanation(SPACE, "missing")) is None
