"""Skeleton nodes: the model, the link kinds and the builders (spec §11; plan §6).

A ``Node`` is a state value (``skeleton/nodes/<node_id>``), so it is a frozen Pydantic model that
round-trips through JSON. ``node_id`` is the thing's own id (message id, entry id, decision id,
command id, outcome message id, dispatch id, plan id, plug-in version ref). Each builder gives the
node its one-line readable summary and the typed links the node carries from its side:

- ``caused``      decision -> the event or timer that woke it
- ``produced``    decision -> entry | command | mission | plan
- ``relied``      decision -> entry it relied on
- ``used``        decision -> plugin_version in force
- ``evidence``    entry -> event
- ``about``       command | mission | plan -> entry
- ``answered``    outcome -> command
- ``reported``    mission -> event (its report)
- ``replaced``, ``contradicts``, ``derived_from``, ``part_of``   entry -> entry

``merge`` is how a node is rewritten: links accumulate, the summary and ``at`` refresh, nothing is
ever deleted. The link-kind constants are defined here (the builders need them) and re-exported by
``links``.
"""

from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.surface.entry import AwareUtc, Entry, LinkKind
from ppma_contracts.envelope import Message

CAUSED = "caused"
PRODUCED = "produced"
RELIED = "relied"
USED = "used"
EVIDENCE = "evidence"
ABOUT = "about"
ANSWERED = "answered"
REPORTED = "reported"
REPLACED = "replaced"
CONTRADICTS = "contradicts"
DERIVED_FROM = "derived_from"
PART_OF = "part_of"
RAN = "ran"
"""worker -> the missions (dispatch nodes) it ran (ADR-0041 point 8)."""

PLUGIN_REF_PREFIX = "plugin:"
"""Prefix of a plug-in version ref (``plugin:<kind>/<name>@<version>``); its node lives in
``records.SYSTEM_SPACE``."""

_ENTRY_LINK_KINDS: dict[LinkKind, str] = {
    LinkKind.CONTRADICTS: CONTRADICTS,
    LinkKind.DERIVED_FROM: DERIVED_FROM,
    LinkKind.PART_OF: PART_OF,
    LinkKind.ABOUT: ABOUT,
}
"""An entry's own typed links as skeleton link kinds (``evidence_for`` is entry -> event and is
carried by the entry's evidence replicas instead)."""


class NodeKind(StrEnum):
    """What a node stands for."""

    EVENT = "event"
    ENTRY = "entry"
    DECISION = "decision"
    COMMAND = "command"
    OUTCOME = "outcome"
    MISSION = "mission"
    PLAN = "plan"
    PLUGIN_VERSION = "plugin_version"
    WORKER = "worker"
    """A mission Worker that left the live set: retired or archived (ADR-0041 point 8)."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class SkeletonLink(_Frozen):
    """A typed link from the node that carries it to ``to`` (another node id)."""

    kind: str
    to: str


class Node(_Frozen):
    """One skeleton node: its kind, one readable line, when, its links and a few string refs."""

    node_id: str
    kind: NodeKind
    summary: str
    at: AwareUtc
    links: tuple[SkeletonLink, ...] = ()
    refs: dict[str, str] = Field(default_factory=dict)


def _links(kind: str, targets: Iterable[str]) -> tuple[SkeletonLink, ...]:
    return tuple(SkeletonLink(kind=kind, to=target) for target in targets)


# ------------------------------------------------------------------ builders
def event_node(message: Message, summary: str, *, at: datetime) -> Node:
    """The node of a recorded event: its type and source app in ``refs``."""
    return Node(
        node_id=message.id,
        kind=NodeKind.EVENT,
        summary=summary,
        at=at,
        refs={"type": message.type, "app": message.source.app},
    )


def entry_node(entry: Entry) -> Node:
    """The node of an entry: ``<category>: <claim text>``, ``(retired)`` when it is.

    Links: ``evidence`` to each evidence event, the entry's own typed links, and ``replaced`` to
    its successor when retired in favour of one.
    """
    summary = f"{entry.category}: {entry.claim.text}"
    if not entry.active:
        summary += " (retired)"
    links = _links(EVIDENCE, (replica.event_id for replica in entry.evidence))
    links += tuple(
        SkeletonLink(kind=_ENTRY_LINK_KINDS[link.kind], to=link.to)
        for link in entry.links
        if link.kind in _ENTRY_LINK_KINDS
    )
    if entry.lifecycle.replaced_by is not None:
        links += _links(REPLACED, (entry.lifecycle.replaced_by,))
    refs = {
        "category": entry.category,
        "origin": entry.origin.value,
        "tier": entry.tier.value,
        "state": entry.lifecycle.state,
    }
    if entry.source_app is not None:
        refs["app"] = entry.source_app
    return Node(
        node_id=entry.entry_id,
        kind=NodeKind.ENTRY,
        summary=summary,
        at=entry.times.last_changed,
        links=links,
        refs=refs,
    )


def decision_node(
    decision_id: str,
    kind: str,
    rationale: str,
    *,
    at: datetime,
    caused_by: str,
    produced: Iterable[str] = (),
    used: Iterable[str] = (),
    relied_on: Iterable[str] = (),
) -> Node:
    """The node of a decision.

    ``caused_by`` is the event id or timer ref that woke it; ``produced`` the ids of what it
    issued or changed (entries, commands, missions, plans); ``used`` the plug-in version refs in
    force; ``relied_on`` the entries it read. ``kind`` is the decision kind's value.
    """
    links = _links(CAUSED, (caused_by,))
    links += _links(RELIED, relied_on)
    links += _links(PRODUCED, produced)
    links += _links(USED, used)
    return Node(
        node_id=decision_id,
        kind=NodeKind.DECISION,
        summary=f"{kind}: {rationale}",
        at=at,
        links=links,
        refs={"kind": kind},
    )


def command_node(
    command_id: str,
    decision_id: str,
    target: str,
    type: str,
    about: Iterable[str],
    *,
    at: datetime,
    summary: str,
) -> Node:
    """The node of an issued command: ``about`` links to the entries it serves."""
    return Node(
        node_id=command_id,
        kind=NodeKind.COMMAND,
        summary=summary,
        at=at,
        links=_links(ABOUT, about),
        refs={"decision_id": decision_id, "target": target, "type": type},
    )


def outcome_node(outcome_id: str, command_id: str, status: str, *, at: datetime) -> Node:
    """The node of a ``command.outcome`` event, ``answered`` -> the command."""
    return Node(
        node_id=outcome_id,
        kind=NodeKind.OUTCOME,
        summary=f"outcome: {status}",
        at=at,
        links=_links(ANSWERED, (command_id,)),
        refs={"command_id": command_id, "status": status},
    )


def mission_node(
    dispatch_id: str,
    decision_id: str,
    goal: str,
    *,
    at: datetime,
    about: Iterable[str] = (),
) -> Node:
    """The node of a dispatched mission: its goal is the summary."""
    return Node(
        node_id=dispatch_id,
        kind=NodeKind.MISSION,
        summary=goal,
        at=at,
        links=_links(ABOUT, about),
        refs={"decision_id": decision_id},
    )


def plan_node(
    plan_id: str,
    version: int,
    decision_id: str,
    about: Iterable[str],
    *,
    at: datetime,
    summary: str,
) -> Node:
    """The node of a plan; the summary and ``refs["version"]`` refresh on each version."""
    return Node(
        node_id=plan_id,
        kind=NodeKind.PLAN,
        summary=summary,
        at=at,
        links=_links(ABOUT, about),
        refs={"version": str(version), "decision_id": decision_id},
    )


def plugin_node(
    ref: str,
    kind: str,
    name: str,
    version: int,
    registered_by: str,
    *,
    at: datetime,
) -> Node:
    """The node of one plug-in version (``records.SYSTEM_SPACE``), as the registrar writes it."""
    return Node(
        node_id=ref,
        kind=NodeKind.PLUGIN_VERSION,
        summary=f"{kind} {name} v{version} registered by {registered_by}",
        at=at,
        refs={
            "kind": kind,
            "name": name,
            "version": str(version),
            "registered_by": registered_by,
        },
    )


def merge(existing: Node | None, new: Node) -> Node:
    """Rewrite a node: links accumulate without duplicates, summary and ``at`` refresh, refs are
    updated by the new ones, and nothing is ever deleted."""
    if existing is None:
        return new
    links = list(existing.links)
    seen = {(link.kind, link.to) for link in links}
    for link in new.links:
        if (link.kind, link.to) not in seen:
            links.append(link)
            seen.add((link.kind, link.to))
    return Node(
        node_id=new.node_id,
        kind=new.kind,
        summary=new.summary,
        at=new.at,
        links=tuple(links),
        refs={**existing.refs, **new.refs},
    )
