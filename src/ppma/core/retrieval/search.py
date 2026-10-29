"""Search: the candidate entry IDs a menu ask may read, in the priority #1767 §5.1 sets.

Four steps, cheapest and most certain first (from #1403 §4):

1. entry IDs the wake really named — **protected**: no limit can drop one;
2. an app-namespaced item ID or handle, resolved to its active entry, and only inside that app;
3. contexts that point at an entry: the links of a root the wake names, open work the wake names,
   and the IDs the ingest gate itself already selected;
4. lexical closeness over the entry's *whole* claim and data, which is what lets a preview-sharing
   entry be found by a word the 100-character preview does not reach.

The result is a tuple of :class:`~ppma.core.retrieval.types.EntryHit`: identity, version and
reasons, never text. Reading the entries themselves is :mod:`ppma.core.retrieval.lookup`, a separate
step with a separate cost, which is the whole point of splitting them (§5.4: `search_max_hits` and
`optional_prefetch_top_k` are two numbers because a short candidate is cheap and full text is not).

The ranking is deliberately not re-invented here: :mod:`ppma.core.ingestor.closeness` already scores
entries for the gate and the slices, and two notions of closeness would let the menu offer an entry
the gate would never have picked. This module borrows that ranking; it must never become something
the ingestor has to import back.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from ppma.core.ingestor.closeness import content_words, entry_tokens, score_entry
from ppma.core.retrieval.types import (
    MAX_LINK_HOPS,
    EntryHit,
    EntryQuery,
    EntryView,
    MatchReason,
    entry_version,
)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
"""Stands in for a creation time only if a candidate somehow left the view; it cannot happen."""

_STRENGTH: dict[MatchReason, int] = {
    MatchReason.ENTRY_ID: 0,
    MatchReason.HANDLE: 1,
    MatchReason.LINK: 2,
    MatchReason.OPEN_WORK: 2,
    MatchReason.GATE_SELECTED: 2,
    MatchReason.LEXICAL: 3,
}
"""Each reason's rank: §5.1's four steps, with the three context sources sharing step 3's rank.

A hit keeps every reason it matched by, ordered by this rank, so ``EntryHit.strongest`` is the
reason that decided the hit and a caller expanding only its best few reads the strongest first.
"""


def search_entries(query: EntryQuery, view: EntryView, *, limit: int) -> tuple[EntryHit, ...]:
    """The candidates ``query`` finds in ``view``, strongest first, at most ``limit`` optional ones.

    ``view`` is the authority: an ID that is not in it cannot be returned, by any reason. The IDs
    the wake named (``query.entry_refs``) are *protected* — they are returned whatever ``limit``
    says, because they are what the request is about and dropping one would silently answer a
    different question. ``limit`` bounds only the candidates search discovered, so the result may
    hold more than ``limit`` hits when the wake named more than that.

    Order is total and deterministic: the named IDs in the order the query gave them, then the rest
    by reason rank, then by score, creation time and ID. Two identical requests therefore produce
    identical hits, which is what makes a recorded read set comparable to a later one.
    """
    if limit < 0:
        raise ValueError("limit cannot be negative")
    if query.empty:
        return ()
    found: dict[str, set[MatchReason]] = {}
    scores: dict[str, int] = {}

    def keep(entry_id: str, reason: MatchReason, score: int | None = None) -> None:
        found.setdefault(entry_id, set()).add(reason)
        if score is not None:
            scores[entry_id] = max(scores.get(entry_id, 0), score)

    protected: list[str] = []
    for ref in query.entry_refs:
        if view.find(ref) is not None:
            keep(ref, MatchReason.ENTRY_ID)
            if ref not in protected:
                protected.append(ref)

    for app, item_id in query.item_refs:
        for entry in view.menu():
            if any(handle.app == app and handle.item_id == item_id for handle in entry.handles):
                keep(entry.entry_id, MatchReason.HANDLE)

    for root_id in query.link_roots:
        for neighbour in _neighbours(view, root_id):
            keep(neighbour, MatchReason.LINK)
    if query.work_refs:
        named_work = set(query.work_refs)
        for entry in view.menu():
            if any(item.id in named_work for item in view.open_work_of(entry.entry_id)):
                keep(entry.entry_id, MatchReason.OPEN_WORK)
    for gate_id in query.gate_ids:
        if view.find(gate_id) is not None:
            keep(gate_id, MatchReason.GATE_SELECTED)

    tokens = content_words([query.text])
    if tokens:
        named = _named_ids(query)
        for entry in view.menu():
            words = entry_tokens(entry)
            work = [
                (item.id, content_words([item.title])) for item in view.open_work_of(entry.entry_id)
            ]
            shares = bool(words & tokens) or any(title & tokens for _, title in work)
            if shares:
                keep(
                    entry.entry_id,
                    MatchReason.LEXICAL,
                    score_entry(entry, words, tokens, named, query.app, work),
                )

    ordered = list(protected)
    rest = sorted(
        (entry_id for entry_id in found if entry_id not in set(protected)),
        key=lambda entry_id: _rank(view, entry_id, found[entry_id], scores),
    )
    ordered.extend(rest[:limit])
    return tuple(
        _hit(view, entry_id, found[entry_id], scores.get(entry_id)) for entry_id in ordered
    )


def _named_ids(query: EntryQuery) -> frozenset[str]:
    """Every ID the query names, the way the ranking reads an ask's IDs (#1114)."""
    return frozenset(
        (
            *query.entry_refs,
            *query.link_roots,
            *query.work_refs,
            *query.gate_ids,
            *(item_id for _, item_id in query.item_refs),
        )
    )


def _neighbours(view: EntryView, root_id: str) -> tuple[str, ...]:
    """The entries within :data:`MAX_LINK_HOPS` of ``root_id`` that this view may read.

    One hop today. A conflict or correction relation that decides correctness must not fall
    outside it, which is why the hop is a rule and not a search parameter (§5.4). The root itself
    is never returned: it is already what the caller named.
    """
    seen: dict[str, None] = {}
    frontier: tuple[str, ...] = (root_id,)
    for _ in range(MAX_LINK_HOPS):
        following: list[str] = []
        for current in frontier:
            entry = view.find(current)
            if entry is None:
                continue
            for link in entry.links:
                if link.to == root_id or link.to in seen or view.find(link.to) is None:
                    continue
                seen[link.to] = None
                following.append(link.to)
        frontier = tuple(following)
    return tuple(seen)


def _rank(
    view: EntryView,
    entry_id: str,
    reasons: set[MatchReason],
    scores: dict[str, int],
) -> tuple[int, int, datetime, str]:
    """A total order for the candidates: reason rank, then score, then creation time and ID."""
    strongest = min(_STRENGTH[reason] for reason in reasons)
    entry = view.find(entry_id)
    first_seen = entry.times.first_seen if entry is not None else _EPOCH
    return (strongest, -scores.get(entry_id, 0), first_seen, entry_id)


def _hit(view: EntryView, entry_id: str, reasons: set[MatchReason], score: int | None) -> EntryHit:
    """The typed hit for one found ID; every ID here came from the view, so it must be in it."""
    entry = view.find(entry_id)
    if entry is None:  # pragma: no cover - the view is what every candidate came from
        raise KeyError(entry_id)
    ordered: Sequence[MatchReason] = tuple(sorted(reasons, key=lambda r: (_STRENGTH[r], r.value)))
    return EntryHit(
        entry_id=entry_id,
        version=entry_version(entry),
        reasons=tuple(ordered),
        score=score,
    )
