"""Tests for ``ppma.core.skeleton.nodes``: the builders, JSON round trips and ``merge``."""

from datetime import timedelta

import pytest

from ppma.core.skeleton import nodes
from ppma.core.skeleton.nodes import Node, NodeKind, SkeletonLink
from ppma.core.surface.entry import (
    Claim,
    Entry,
    Evidence,
    Lifecycle,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from ppma_contracts.envelope import Kind, Message, Source
from tests.core.surface.helpers import T0, at


def _message(
    message_id: str = "01J0000000000000000000EV01", type_: str = "diet.meal_logged"
) -> Message:
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type=type_,
        space="space1",
        source=Source(app="diet", app_version="0.1.0"),
        occurred_at=T0,
        payload={"kcal": 620},
    )


def _entry(
    entry_id: str = "e1",
    *,
    retired: bool = False,
    replaced_by: str | None = None,
    links: tuple[Link, ...] = (),
    evidence: tuple[str, ...] = ("ev1", "ev2"),
) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text="Lunch was 620 kcal"),
        origin=Origin.EXTRACTED,
        source_app="diet",
        confidence=0.8,
        tier=Tier.SITUATION,
        until=at(24),
        links=links,
        lifecycle=Lifecycle(state="retired" if retired else "active", replaced_by=replaced_by),
        times=Times(first_seen=T0, last_seen=at(1), last_changed=at(2)),
        evidence=tuple(Evidence(event_id=event_id, at=T0, summary="meal") for event_id in evidence),
    )


def _links(node: Node) -> set[tuple[str, str]]:
    return {(link.kind, link.to) for link in node.links}


# ------------------------------------------------------------------ builders
def test_event_node_carries_type_and_app() -> None:
    node = nodes.event_node(_message(), "Lunch logged: 620 kcal", at=at(0.5))
    assert node.node_id == "01J0000000000000000000EV01"
    assert node.kind is NodeKind.EVENT
    assert node.summary == "Lunch logged: 620 kcal"
    assert node.at == at(0.5)
    assert node.links == ()
    assert node.refs == {"type": "diet.meal_logged", "app": "diet"}


def test_entry_node_summarises_the_claim_and_links_its_evidence() -> None:
    entry = _entry(
        links=(
            Link(kind=LinkKind.CONTRADICTS, to="e9"),
            Link(kind=LinkKind.DERIVED_FROM, to="e8"),
            Link(kind=LinkKind.PART_OF, to="e7"),
            Link(kind=LinkKind.ABOUT, to="e6"),
            Link(kind=LinkKind.EVIDENCE_FOR, to="e5"),
        )
    )
    node = nodes.entry_node(entry)
    assert node.node_id == "e1"
    assert node.kind is NodeKind.ENTRY
    assert node.summary == "fact: Lunch was 620 kcal"
    assert node.at == entry.times.last_changed
    assert _links(node) == {
        ("evidence", "ev1"),
        ("evidence", "ev2"),
        ("contradicts", "e9"),
        ("derived_from", "e8"),
        ("part_of", "e7"),
        ("about", "e6"),
    }
    assert node.refs["category"] == "fact"
    assert node.refs["origin"] == "extracted"
    assert node.refs["app"] == "diet"


def test_retired_entry_node_says_so_and_links_its_successor() -> None:
    node = nodes.entry_node(_entry(retired=True, replaced_by="e2"))
    assert node.summary == "fact: Lunch was 620 kcal (retired)"
    assert ("replaced", "e2") in _links(node)
    assert node.refs["state"] == "retired"


def test_decision_node_links_cause_relied_produced_and_used() -> None:
    node = nodes.decision_node(
        "d1",
        "issue_command",
        "the user asked for a reminder",
        at=T0,
        caused_by="ev1",
        produced=("c1", "m1"),
        used=("plugin:category/health.meal@2",),
        relied_on=("e1",),
    )
    assert node.kind is NodeKind.DECISION
    assert node.summary == "issue_command: the user asked for a reminder"
    assert node.refs == {"kind": "issue_command"}
    assert [(link.kind, link.to) for link in node.links] == [
        ("caused", "ev1"),
        ("relied", "e1"),
        ("produced", "c1"),
        ("produced", "m1"),
        ("used", "plugin:category/health.meal@2"),
    ]


def test_command_outcome_mission_and_plan_nodes() -> None:
    command = nodes.command_node(
        "c1", "d1", "calendar", "add_block", ("e1",), at=T0, summary="Add a 30 min run at 7:00"
    )
    assert command.kind is NodeKind.COMMAND
    assert _links(command) == {("about", "e1")}
    assert command.refs == {"decision_id": "d1", "target": "calendar", "type": "add_block"}

    outcome = nodes.outcome_node("o1", "c1", "executed", at=at(1))
    assert outcome.kind is NodeKind.OUTCOME
    assert outcome.summary == "outcome: executed"
    assert _links(outcome) == {("answered", "c1")}
    assert outcome.refs == {"command_id": "c1", "status": "executed"}

    mission = nodes.mission_node("m1", "d1", "Find a recipe under 600 kcal", at=T0, about=("e1",))
    assert mission.kind is NodeKind.MISSION
    assert mission.summary == "Find a recipe under 600 kcal"
    assert _links(mission) == {("about", "e1")}
    assert mission.refs == {"decision_id": "d1"}

    plan = nodes.plan_node("p1", 2, "d1", ("e1", "e2"), at=T0, summary="Weigh in every Monday")
    assert plan.kind is NodeKind.PLAN
    assert plan.refs == {"version": "2", "decision_id": "d1"}
    assert _links(plan) == {("about", "e1"), ("about", "e2")}


def test_plugin_node_has_the_shape_the_registrar_writes() -> None:
    node = nodes.plugin_node(
        "plugin:category/health.meal@3", "category", "health.meal", 3, "health", at=T0
    )
    assert node.model_dump(mode="json") == {
        "node_id": "plugin:category/health.meal@3",
        "kind": "plugin_version",
        "summary": "category health.meal v3 registered by health",
        "at": T0.isoformat().replace("+00:00", "Z"),
        "links": [],
        "refs": {
            "kind": "category",
            "name": "health.meal",
            "version": "3",
            "registered_by": "health",
        },
    }


# ------------------------------------------------------------------ model
def test_node_round_trips_through_json_and_is_frozen() -> None:
    node = nodes.decision_node("d1", "noop", "nothing to do", at=T0, caused_by="timer:t1")
    dumped = node.model_dump(mode="json")
    assert dumped["kind"] == "decision"
    assert Node.model_validate(dumped) == node
    assert Node.model_validate_json(node.model_dump_json()) == node
    with pytest.raises(ValueError, match="frozen"):
        node.summary = "changed"  # type: ignore[misc]


def test_node_rejects_a_naive_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        Node(node_id="x", kind=NodeKind.EVENT, summary="s", at=T0.replace(tzinfo=None))


# ------------------------------------------------------------------ merge
def test_merge_with_no_existing_node_is_the_new_node() -> None:
    node = nodes.event_node(_message(), "Lunch logged", at=T0)
    assert nodes.merge(None, node) is node


def test_merge_accumulates_links_refreshes_summary_and_never_drops_a_link() -> None:
    existing = Node(
        node_id="p1",
        kind=NodeKind.PLAN,
        summary="Weigh in every Monday",
        at=T0,
        links=(SkeletonLink(kind="about", to="e1"), SkeletonLink(kind="about", to="e2")),
        refs={"version": "1", "decision_id": "d1"},
    )
    new = Node(
        node_id="p1",
        kind=NodeKind.PLAN,
        summary="Weigh in every Monday and Thursday",
        at=T0 + timedelta(days=1),
        links=(SkeletonLink(kind="about", to="e2"), SkeletonLink(kind="about", to="e3")),
        refs={"version": "2"},
    )
    merged = nodes.merge(existing, new)
    assert merged.summary == "Weigh in every Monday and Thursday"
    assert merged.at == T0 + timedelta(days=1)
    assert [(link.kind, link.to) for link in merged.links] == [
        ("about", "e1"),
        ("about", "e2"),
        ("about", "e3"),
    ]
    assert merged.refs == {"version": "2", "decision_id": "d1"}
    assert set(existing.links) <= set(merged.links)
