"""Skeleton links: the link kinds, the state keys, the deltas and the raw pointers (spec §11).

``skeleton_deltas`` turns a set of nodes into ``Delta``s a commit writes alongside the change
they describe (plan §6: same commit, nothing deleted). ``pointed_events`` lists the raw events
an active entry's evidence still points to: v0 tracks them and deletes nothing.
"""

from collections.abc import Iterable, Mapping

from ppma.core.decisions import Delta
from ppma.core.skeleton.nodes import (
    ABOUT,
    ANSWERED,
    CAUSED,
    CONTRADICTS,
    DERIVED_FROM,
    EVIDENCE,
    PART_OF,
    PRODUCED,
    RELIED,
    REPLACED,
    REPORTED,
    USED,
    Node,
    merge,
)
from ppma.core.surface.entry import Entry

__all__ = [
    "ABOUT",
    "ANSWERED",
    "CAUSED",
    "CONTRADICTS",
    "DERIVED_FROM",
    "EVIDENCE",
    "NODES_PREFIX",
    "PART_OF",
    "PRODUCED",
    "RELIED",
    "REPLACED",
    "REPORTED",
    "USED",
    "node_key",
    "pointed_events",
    "skeleton_deltas",
]

NODES_PREFIX = "skeleton/nodes/"
"""Prefix of every skeleton node record in a space."""


def node_key(node_id: str) -> str:
    """``skeleton/nodes/<node_id>``."""
    return f"{NODES_PREFIX}{node_id}"


def skeleton_deltas(nodes: Iterable[Node], *, existing: Mapping[str, Node]) -> tuple[Delta, ...]:
    """One ``Delta`` per node, each merged onto its ``existing`` node (by id) when there is one.

    Two nodes with the same id in ``nodes`` merge in order into one delta.
    """
    merged: dict[str, Node] = {}
    for node in nodes:
        before = merged.get(node.node_id, existing.get(node.node_id))
        merged[node.node_id] = merge(before, node)
    return tuple(
        Delta(key=node_key(node_id), value=node.model_dump(mode="json"))
        for node_id, node in merged.items()
    )


def pointed_events(entries: Iterable[Entry]) -> set[str]:
    """The raw event ids any active entry's evidence names (spec §11: tracked, never deleted)."""
    return {replica.event_id for entry in entries if entry.active for replica in entry.evidence}
