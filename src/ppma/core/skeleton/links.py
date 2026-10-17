"""Skeleton links: the link kinds, the state keys, the deltas and the raw pointers (spec §11).

``skeleton_deltas`` turns a set of nodes into ``Delta``s a commit writes alongside the change
they describe (plan §6: same commit, nothing deleted). ``pointed_events`` lists the raw events
an active entry's evidence still points to: v0 tracks them and deletes nothing.
"""

from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote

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
from ppma.storage.ports.read import StateReader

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


async def node_links(
    state: StateReader, space: str, node_id: str, inline: Iterable[Mapping[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Read independent links, keeping legacy inline links and their original order (#294)."""
    links = {(item["kind"], item["to"]): dict(item) for item in inline}
    prefix = f"skeleton/links/{quote(node_id, safe='')}/"
    records = await state.list(space, prefix=prefix)
    for record in sorted(
        records, key=lambda row: (row.version, row.value.get("order", 0), row.key)
    ):
        item = record.value
        links[(item["kind"], item["to"])] = {"kind": item["kind"], "to": item["to"]}
    return list(links.values())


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
    """Pending/legacy pointers of active entries; see ``stored_pointed_events`` for cold reads."""
    return {replica.event_id for entry in entries if entry.active for replica in entry.evidence}


async def stored_pointed_events(
    state: StateReader, space: str, entries: Iterable[Entry]
) -> set[str]:
    """Explicitly read cold pointers for retention/audit; never load them for model context."""
    active = tuple(entry for entry in entries if entry.active)
    found = pointed_events(active)
    for entry in active:
        prefix = f"surface/evidence/{quote(entry.entry_id, safe='')}/"
        for record in await state.list(space, prefix=prefix):
            found.add(str(record.value["event_id"]))
    return found
