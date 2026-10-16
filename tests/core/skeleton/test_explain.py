"""Tests for ``ppma.core.skeleton.explain``: a decision in words, over an in-memory state."""

import asyncio
from collections.abc import Iterable

from ppma.core import records
from ppma.core.decisions import BasisRef, DecisionKind, Delta
from ppma.core.skeleton import nodes
from ppma.core.skeleton.explain import explain
from ppma.core.skeleton.links import skeleton_deltas
from ppma.core.skeleton.nodes import Node
from ppma.core.surface.entry import Claim, Entry, Evidence, Origin, Tier, Times
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from tests.core.surface.helpers import T0, at

_SPACE = "space1"
_DECISION = "01J0000000000000000000DC01"
_EVENT = "01J0000000000000000000EV01"
_COMMAND = "01J0000000000000000000CM01"
_PLUGIN = "plugin:category/health.meal@2"


def _message() -> Message:
    return Message(
        id=_EVENT,
        kind=Kind.EVENT,
        type="diet.meal_logged",
        space=_SPACE,
        source=Source(app="diet", app_version="0.1.0"),
        occurred_at=T0,
        payload={"kcal": 620},
    )


def _entry(entry_id: str, category: str, text: str) -> Entry:
    return Entry(
        entry_id=entry_id,
        category=category,
        claim=Claim(text=text),
        origin=Origin.EXTRACTED,
        source_app="diet",
        confidence=0.8,
        tier=Tier.SITUATION,
        until=at(24),
        times=Times(first_seen=T0, last_seen=T0, last_changed=T0),
        evidence=(Evidence(event_id=_EVENT, at=T0, summary="meal"),),
    )


async def _write(state: InMemoryStateStore, space: str, deltas: Iterable[Delta]) -> None:
    provenance = CommitProvenance(
        actor="test", trigger=_EVENT, decision_id=_DECISION, basis=(), at=T0
    )
    await state.commit(space, [StateChange(key=d.key, value=d.value) for d in deltas], provenance)


def _decision_record(decision_id: str = _DECISION) -> Delta:
    return records.decision_delta(
        decision_id,
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="lunch pushed the day over the target",
        basis=(BasisRef("event", _EVENT), BasisRef("memory", "e1")),
        trigger=_EVENT,
    )


async def _state_with_skeleton() -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: T0)
    plugin = nodes.plugin_node(_PLUGIN, "category", "health.meal", 2, "health", at=T0)
    await _write(state, records.SYSTEM_SPACE, skeleton_deltas([plugin], existing={}))
    skeleton: list[Node] = [
        nodes.event_node(_message(), "Lunch logged: 620 kcal", at=T0),
        nodes.entry_node(_entry("e1", "fact", "Lunch was 620 kcal")),
        nodes.entry_node(_entry("e2", "goal", "Stay under 1800 kcal today")),
        nodes.decision_node(
            _DECISION,
            DecisionKind.ISSUE_COMMAND.value,
            "lunch pushed the day over the target",
            at=T0,
            caused_by=_EVENT,
            produced=(_COMMAND,),
            used=(_PLUGIN,),
            relied_on=("e1", "e2"),
        ),
        nodes.command_node(
            _COMMAND,
            _DECISION,
            "workout",
            "suggest_session",
            ("e2",),
            at=T0,
            summary="Suggest a 30 minute run this evening",
        ),
    ]
    await _write(state, _SPACE, [_decision_record(), *skeleton_deltas(skeleton, existing={})])
    return state


def test_explain_reads_well_and_walks_one_hop() -> None:
    async def scenario() -> None:
        state = await _state_with_skeleton()
        explanation = await explain(state, _SPACE, _DECISION)
        assert explanation is not None
        assert explanation.decision_id == _DECISION
        assert explanation.rationale == "lunch pushed the day over the target"
        assert [(item.kind, item.ref) for item in explanation.basis] == [
            ("event", _EVENT),
            ("memory", "e1"),
        ]

        summary = explanation.summary
        assert summary is not None
        assert "Lunch logged: 620 kcal" in summary
        assert "issue a command" in summary
        assert "lunch pushed the day over the target" in summary
        assert "fact: Lunch was 620 kcal" in summary
        assert "goal: Stay under 1800 kcal today" in summary
        assert "a command: Suggest a 30 minute run this evening" in summary
        assert "category health.meal v2 registered by health" in summary
        assert _DECISION not in summary
        assert _EVENT not in summary
        assert _COMMAND not in summary
        assert _PLUGIN not in summary

        assert [(step.kind, step.ref, step.summary) for step in explanation.steps] == [
            ("event", _EVENT, "Lunch logged: 620 kcal"),
            ("entry", "e1", "fact: Lunch was 620 kcal"),
            ("entry", "e2", "goal: Stay under 1800 kcal today"),
            ("command", _COMMAND, "Suggest a 30 minute run this evening"),
            ("plugin_version", _PLUGIN, "category health.meal v2 registered by health"),
        ]

    asyncio.run(scenario())


def test_explain_without_a_node_returns_rationale_and_basis_only() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: T0)
        await _write(state, _SPACE, [_decision_record()])
        explanation = await explain(state, _SPACE, _DECISION)
        assert explanation is not None
        assert explanation.rationale == "lunch pushed the day over the target"
        assert len(explanation.basis) == 2
        assert explanation.summary is None
        assert explanation.steps == []

    asyncio.run(scenario())


def test_explain_of_an_unknown_decision_is_none() -> None:
    async def scenario() -> None:
        state = await _state_with_skeleton()
        assert await explain(state, _SPACE, "01J0000000000000000000DC99") is None
        assert await explain(state, "other", _DECISION) is None

    asyncio.run(scenario())


def test_explain_words_a_link_whose_node_is_missing() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: T0)
        decision = nodes.decision_node(
            _DECISION, "noop", "nothing to do", at=T0, caused_by="timer:attention/x"
        )
        await _write(state, _SPACE, [_decision_record(), *skeleton_deltas([decision], existing={})])
        explanation = await explain(state, _SPACE, _DECISION)
        assert explanation is not None
        assert explanation.summary == (
            "Woken by something no longer on record. It decided to do nothing: nothing to do."
        )
        assert [(step.kind, step.ref) for step in explanation.steps] == [
            ("caused", "timer:attention/x")
        ]

    asyncio.run(scenario())
