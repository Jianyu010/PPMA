"""Tests for ``ppma.core.skeleton.links``: keys, deltas against existing nodes, raw pointers."""

from ppma.core.skeleton import links
from ppma.core.skeleton.nodes import Node, NodeKind, SkeletonLink
from ppma.core.surface.entry import (
    Claim,
    Entry,
    Evidence,
    Lifecycle,
    Origin,
    Tier,
    Times,
)
from tests.core.surface.helpers import T0


def _entry(entry_id: str, *evidence: str, retired: bool = False) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text="x"),
        origin=Origin.INFERRED,
        confidence=0.5,
        tier=Tier.PROFILE,
        lifecycle=Lifecycle(state="retired" if retired else "active"),
        times=Times(first_seen=T0, last_seen=T0, last_changed=T0),
        evidence=tuple(Evidence(event_id=e, at=T0, summary="s") for e in evidence),
    )


def _node(node_id: str, *targets: str, summary: str = "s") -> Node:
    return Node(
        node_id=node_id,
        kind=NodeKind.DECISION,
        summary=summary,
        at=T0,
        links=tuple(SkeletonLink(kind="produced", to=t) for t in targets),
    )


def test_link_kinds_are_reexported_and_node_key_has_the_prefix() -> None:
    assert links.CAUSED == "caused"
    assert links.PRODUCED == "produced"
    assert links.EVIDENCE == "evidence"
    assert links.ABOUT == "about"
    assert links.ANSWERED == "answered"
    assert links.REPORTED == "reported"
    assert links.USED == "used"
    assert links.REPLACED == "replaced"
    assert links.CONTRADICTS == "contradicts"
    assert links.DERIVED_FROM == "derived_from"
    assert links.PART_OF == "part_of"
    assert links.node_key("d1") == "skeleton/nodes/d1"
    assert links.node_key("d1").startswith(links.NODES_PREFIX)


def test_skeleton_deltas_merge_onto_existing_nodes_and_keep_their_links() -> None:
    existing = {"d1": _node("d1", "c1", summary="old")}
    deltas = links.skeleton_deltas(
        [_node("d1", "c2", summary="new"), _node("d2", "c3")], existing=existing
    )
    assert [delta.key for delta in deltas] == ["skeleton/nodes/d1", "skeleton/nodes/d2"]
    first = Node.model_validate(deltas[0].value)
    assert first.summary == "new"
    assert [(link.kind, link.to) for link in first.links] == [
        ("produced", "c1"),
        ("produced", "c2"),
    ]
    second = Node.model_validate(deltas[1].value)
    assert second.links == (SkeletonLink(kind="produced", to="c3"),)
    assert all(delta.value is not None for delta in deltas)


def test_skeleton_deltas_fold_repeated_ids_into_one_delta() -> None:
    deltas = links.skeleton_deltas([_node("d1", "c1"), _node("d1", "c2")], existing={})
    assert len(deltas) == 1
    node = Node.model_validate(deltas[0].value)
    assert {link.to for link in node.links} == {"c1", "c2"}


def test_pointed_events_names_evidence_of_active_entries_only() -> None:
    entries = [
        _entry("e1", "ev1", "ev2"),
        _entry("e2", "ev2", "ev3"),
        _entry("e3", "ev4", retired=True),
        _entry("e4"),
    ]
    assert links.pointed_events(entries) == {"ev1", "ev2", "ev3"}
    assert links.pointed_events([]) == set()
