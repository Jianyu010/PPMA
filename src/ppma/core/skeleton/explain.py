"""``explain``: a decision in words, from its record and one hop of its skeleton (PPMA#255).

The stored decision record gives ``rationale`` and ``basis`` as the legacy views do, so a decision
without a skeleton node still explains (``summary=None``, no steps). With a node, its links are
walked one hop and composed into one paragraph a person can read without ever seeing an id: what
woke it, what it decided, what it relied on, what it issued, which rules were in force. Ids appear
only in each step's ``ref``.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from ppma.core import records
from ppma.core.skeleton.links import node_key, node_links
from ppma.core.skeleton.nodes import (
    CAUSED,
    PLUGIN_REF_PREFIX,
    PRODUCED,
    RELIED,
    USED,
    Node,
    NodeKind,
    SkeletonLink,
)
from ppma.storage.ports.read import StateReader
from ppma_contracts.explain import ExplainStep, Explanation

_READING_ORDER = (CAUSED, RELIED, PRODUCED, USED)
"""Link kinds in the order the paragraph tells them; other kinds follow in node order."""

_DECIDED = {
    "noop": "do nothing",
    "update_state": "update what it holds",
    "issue_command": "issue a command",
    "dispatch": "start a mission",
}
"""The decision kinds in words; an unknown kind reads as itself."""


@dataclass(frozen=True, slots=True)
class _Hop:
    link: SkeletonLink
    node: Node | None

    @property
    def summary(self) -> str:
        return self.node.summary if self.node is not None else "something no longer on record"

    @property
    def kind(self) -> str:
        return self.node.kind.value if self.node is not None else self.link.kind


async def explain(state: StateReader, space: str, decision_id: str) -> Explanation | None:
    """The decision's rationale and basis, plus its readable summary and steps when it has a node.

    Returns ``None`` when no decision record exists. A plug-in version node is read from
    ``records.SYSTEM_SPACE``; any other link is read from ``space`` first and, failing that, from
    ``SYSTEM_SPACE``. A link whose node is missing still yields a step, worded as such.
    """
    record = await state.get(space, records.decision_key(decision_id))
    if record is None:
        return None
    explanation = Explanation(
        decision_id=decision_id,
        rationale=record.value["rationale"],
        basis=records.basis_items(record.value),
    )
    node_record = await state.get(space, node_key(decision_id))
    if node_record is None:
        return explanation
    node = Node.model_validate(node_record.value)
    links = await node_links(state, space, decision_id, (link.model_dump() for link in node.links))
    hops = [
        _Hop(link, await _linked(state, space, link))
        for link in _ordered(tuple(SkeletonLink.model_validate(item) for item in links))
    ]
    steps = [ExplainStep(kind=hop.kind, ref=hop.link.to, summary=hop.summary) for hop in hops]
    return explanation.model_copy(update={"summary": _paragraph(node, hops), "steps": steps})


def _ordered(links: tuple[SkeletonLink, ...]) -> list[SkeletonLink]:
    rank = {kind: index for index, kind in enumerate(_READING_ORDER)}
    return sorted(links, key=lambda link: rank.get(link.kind, len(rank)))


async def _linked(state: StateReader, space: str, link: SkeletonLink) -> Node | None:
    spaces = (
        (records.SYSTEM_SPACE,)
        if link.to.startswith(PLUGIN_REF_PREFIX)
        else (space, records.SYSTEM_SPACE)
    )
    for candidate in spaces:
        record = await state.get(candidate, node_key(link.to))
        if record is not None:
            return Node.model_validate(record.value)
    return None


def _paragraph(node: Node, hops: list[_Hop]) -> str:
    by_kind: dict[str, list[_Hop]] = {}
    for hop in hops:
        by_kind.setdefault(hop.link.kind, []).append(hop)
    sentences: list[str] = []
    woke = by_kind.get(CAUSED, [])
    if woke:
        sentences.append(f"Woken by {_join(hop.summary for hop in woke)}.")
    kind = node.refs.get("kind", "")
    rationale = node.summary.removeprefix(f"{kind}: ") if kind else node.summary
    decided = _DECIDED.get(kind, kind or "decide")
    sentences.append(f"It decided to {decided}: {rationale.rstrip('.')}.")
    relied = by_kind.get(RELIED, [])
    if relied:
        sentences.append(f"It relied on {_join(hop.summary for hop in relied)}.")
    produced = by_kind.get(PRODUCED, [])
    if produced:
        sentences.append(f"It issued {_join(_issued(hop) for hop in produced)}.")
    used = by_kind.get(USED, [])
    if used:
        sentences.append(f"Rules in force: {_join(hop.summary for hop in used)}.")
    return " ".join(sentences)


def _issued(hop: _Hop) -> str:
    if hop.node is None:
        return hop.summary
    noun = {
        NodeKind.COMMAND: "a command",
        NodeKind.MISSION: "a mission",
        NodeKind.PLAN: "a plan",
        NodeKind.ENTRY: "an entry",
    }.get(hop.node.kind)
    return f"{noun}: {hop.summary}" if noun else hop.summary


def _join(parts: Iterable[str]) -> str:
    items = [part for part in parts if part]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]
