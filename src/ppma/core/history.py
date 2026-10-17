"""Cold evidence and skeleton edges, split at the atomic commit boundary (#294).

Working proposals retain only newly added replicas/edges. Hot records carry a total evidence
count and timestamps; readers load cold records explicitly for explain, imports and exports.
Old inline records remain readable and are externalised on start or their next write.
"""

import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import quote, unquote

from pydantic import ValidationError

from ppma.core.decisions import Delta
from ppma.core.skeleton.nodes import Node
from ppma.core.surface.entry import Entry, Evidence
from ppma.storage.ports.read import StateReader, StateRecord

ENTRIES = "surface/entries/"
EVIDENCE = "surface/evidence/"
NODES = "skeleton/nodes/"
LINKS = "skeleton/links/"
_LOG = logging.getLogger(__name__)


def component(value: str) -> str:
    """Escape separators (plug-in node ids contain slashes) to keep prefix reads isolated."""
    return quote(value, safe="")


def evidence_prefix(entry_id: str) -> str:
    return f"{EVIDENCE}{component(entry_id)}/"


def links_prefix(node_id: str) -> str:
    return f"{LINKS}{component(node_id)}/"


def externalise(deltas: Iterable[Delta]) -> tuple[Delta, ...]:
    """Split hot values and cold append-only records into deltas for the SAME transaction.

    One event may add several replicas in a batch; keep them together under its event key,
    preserving their order and the historical observation count. Replaying the same proposal
    rewrites the same keys rather than appending duplicate evidence or links.
    """
    result: dict[str, Delta] = {}
    for delta in deltas:
        value = delta.value
        if value is None:
            result[delta.key] = delta
            continue
        if delta.key.startswith(ENTRIES):
            entry_id = delta.key.removeprefix(ENTRIES)
            replicas = value.get("evidence", [])
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for replica in replicas:
                groups[replica["event_id"]].append(dict(replica))
            for event_id, observations in groups.items():
                key = f"{evidence_prefix(entry_id)}{component(event_id)}"
                result[key] = Delta(key, {"event_id": event_id, "replicas": observations})
            hot = {key: item for key, item in value.items() if key != "evidence"}
            hot["evidence_count"] = value.get("evidence_count", len(replicas))
            delta = Delta(delta.key, hot)
        elif delta.key.startswith(NODES):
            node_id = delta.key.removeprefix(NODES)
            for order, link in enumerate(value.get("links", [])):
                key = f"{links_prefix(node_id)}{component(link['kind'])}/{component(link['to'])}"
                result[key] = Delta(key, {**link, "order": order})
            delta = Delta(delta.key, {key: item for key, item in value.items() if key != "links"})
        result[delta.key] = delta
    return tuple(result.values())


async def legacy_deltas(state: StateReader, space: str) -> tuple[Delta, ...]:
    """Legacy hot rows to split, including retired entries. No model or eager cold read."""
    found: list[Delta] = []
    for prefix, field in ((ENTRIES, "evidence"), (NODES, "links")):
        for record in await state.list(space, prefix=prefix):
            if field in record.value:
                try:
                    if prefix == ENTRIES:
                        Entry.model_validate(record.value)
                    else:
                        Node.model_validate(record.value)
                except ValidationError:
                    _LOG.warning("History migration skipped malformed record %r", record.key)
                    continue
                found.append(Delta(record.key, dict(record.value)))
    return tuple(found)


async def evidence_for(state: StateReader, space: str, entry: Entry) -> tuple[Evidence, ...]:
    """Explicit cold read; inline fallback supports a legacy space before its next start."""
    replicas = list(entry.evidence)
    for record in await state.list(space, prefix=evidence_prefix(entry.entry_id)):
        replicas.extend(Evidence.model_validate(item) for item in record.value["replicas"])
    return tuple(sorted(replicas, key=lambda item: (item.at, item.event_id)))


def inline_history(records: Sequence[StateRecord]) -> tuple[StateRecord, ...]:
    """Reconstruct the version-1 export from one snapshot, without additional state reads.

    Cold rows disappear from state/other; entries regain replicas and nodes regain links.
    This is an explicit history operation, never used to prepare model context.
    """
    evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
    edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in sorted(
        records, key=lambda row: (row.version, row.value.get("order", 0), row.key)
    ):
        if record.key.startswith(EVIDENCE):
            entry_id = unquote(record.key.removeprefix(EVIDENCE).split("/", 1)[0])
            evidence[entry_id].extend(record.value["replicas"])
        elif record.key.startswith(LINKS):
            node_id = unquote(record.key.removeprefix(LINKS).split("/", 1)[0])
            edges[node_id].append({"kind": record.value["kind"], "to": record.value["to"]})
    result: list[StateRecord] = []
    for record in records:
        value = dict(record.value)
        if record.key.startswith((EVIDENCE, LINKS)):
            continue
        if record.key.startswith(ENTRIES):
            entry_id = record.key.removeprefix(ENTRIES)
            value.pop("evidence_count", None)
            value["evidence"] = [*value.get("evidence", []), *evidence[entry_id]]
        elif record.key.startswith(NODES):
            node_id = record.key.removeprefix(NODES)
            unique = {
                (link["kind"], link["to"]): link
                for link in [*value.get("links", []), *edges[node_id]]
            }
            value["links"] = list(unique.values())
        result.append(replace(record, value=value))
    return tuple(result)
