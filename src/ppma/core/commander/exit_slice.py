"""The exit check's surface slice (#1169): the expiring entry's neighbourhood, under a budget.

An exit check only asks whether one entry still matters, yet it used to read the whole external
surface: on the owner's install 150-226k tokens per passing ``until``, mostly uncached because exit
checks are spread out in time. Like the gate's slice (#950, ``ingestor.gate_slice``), this module
picks with no model the external entries most likely to bear on the entry: what it links to and
what links to it, the entries its open work or held work is also about, the same app's entries,
then shared words. The entry itself is left out, and so is the work about it: ``ENTRY`` already
shows both, titles and answers included, so an oversize line or a big answer cannot be sent twice
(#1187). Unlike the gate's, an entry
with none of these is left out even when there is room: it costs tokens and adds its labels to the
ask for nothing. The ranked entries are added while the rendered slice stays under
``EXIT_SLICE_TOKENS``; a surface small enough to fit is returned whole, so replay cassettes and
small spaces see no change. The same entry and surface always give the same slice.
"""

import json
from collections.abc import Iterable, Mapping, Sequence

from ppma.core.ingestor.gate_slice import content_words
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import (
    OpenWorkItem,
    estimate_tokens,
    render_entry,
    render_surface,
)

EXIT_SLICE_TOKENS = 6000
"""How many estimated tokens of entries the exit check's ``SURFACE_EXTERNAL`` may carry.

Counted like the gate's slice (``render.estimate_tokens``: ``ceil(chars / 4)``). A little more
than the gate's 4000: the exit check weighs one entry against its whole neighbourhood.
"""

_FRAME_TOKENS = 4
"""Reserve for the ``[]`` wrapper and the joins, so the additive budget never overshoots."""

Work = Mapping[str, Sequence[OpenWorkItem]]


def _words(entry: Entry) -> frozenset[str]:
    """The content words of an entry's claim text: the gate's, filler words dropped (#1177)."""
    return content_words((entry.claim.text,))


def _work_ids(entry: Entry, open_work: Work) -> frozenset[str]:
    """The work an entry hangs on: its open commands, dispatches and plans, and its held work."""
    ids = {item.id for item in open_work.get(entry.entry_id, ())}
    if entry.hold is not None:
        ids.add(entry.hold.work)
    return frozenset(ids)


def _score(entry: Entry, other: Entry, open_work: Work, words: frozenset[str]) -> int:
    """How close ``other`` is to ``entry``: links either way, shared work, app, shared words."""
    score = 0
    if any(link.to == other.entry_id for link in entry.links):
        score += 100
    if any(link.to == entry.entry_id for link in other.links):
        score += 100
    if _work_ids(entry, open_work) & _work_ids(other, open_work):
        score += 50
    if entry.source_app is not None and other.source_app == entry.source_app:
        score += 10
    return score + 2 * len(words & _words(other))


def _cost(entry: Entry, open_work: Work) -> int:
    """An entry's rendered token cost (+1 for its separator)."""
    line = json.dumps(
        render_entry(entry, open_work.get(entry.entry_id, ()), work_answers=False),
        ensure_ascii=False,
    )
    return estimate_tokens(line) + 1


def slice_work(entry: Entry, open_work: Work) -> Work:
    """The work mapping a slice renders with: ``open_work`` minus the entry's own items.

    ``open_work`` maps one item to every entry it is about, and ``ENTRY`` already shows the
    expiring entry's items with their titles and answers: a neighbour selected into the slice
    would re-render them, so one big answer could be sent twice and blow the budget from inside
    a small line (#1187 F1). Scoring still reads ``open_work`` whole: shared work is still why
    a neighbour is close.
    """
    mine = {item.id for item in open_work.get(entry.entry_id, ())}
    if not mine:
        return open_work
    return {
        entry_id: [item for item in items if item.id not in mine]
        for entry_id, items in open_work.items()
    }


def fits(external: Iterable[Entry], open_work: Work) -> bool:
    """Whether the whole external surface fits ``EXIT_SLICE_TOKENS``, so the ask shows it whole.

    The caller asks this, not whether ``select`` returned every entry: an internal expiring
    entry is not on the surface, so its slice can hold every external entry and still be a
    slice, rendered without the entry's work (#1187 F1).
    """
    return (
        estimate_tokens(render_surface(list(external), open_work, work_answers=False))
        <= EXIT_SLICE_TOKENS
    )


def select(entry: Entry, external: Iterable[Entry], open_work: Work) -> list[Entry]:
    """The external entries closest to ``entry``, rendered size within ``EXIT_SLICE_TOKENS``.

    ``external`` is the external surface as split (bare holds already left out, #1112). A
    surface that fits is returned whole, so a caller that has not asked ``fits`` yet gets the
    same answer both ways; otherwise ``slice_neighbours`` picks the neighbourhood.
    """
    external = list(external)
    if fits(external, open_work):
        return external  # the whole surface fits: nothing to choose
    return slice_neighbours(entry, external, open_work)


def slice_neighbours(entry: Entry, external: Iterable[Entry], open_work: Work) -> list[Entry]:
    """The external entries closest to ``entry``, for a surface ``fits`` already rejected.

    The caller has measured the whole surface against ``EXIT_SLICE_TOKENS`` (``fits``):
    rendering it again just to choose the same slice would double the check's biggest cost
    (#1228), so this helper assumes the answer was ``False``. The entry itself is not among
    the neighbours: ``ENTRY`` shows it with its open work, so the slice carries its
    neighbourhood only and an oversize line cannot blow the budget twice over (#1187). The
    closest neighbour always stays, even alone over the budget: the check never reads nothing
    but the entry.
    """
    # The slice renders without the entry's own work (``ENTRY`` shows it, #1187 F1); scoring
    # below still reads the whole mapping, shared work included.
    work = slice_work(entry, open_work)
    others = [other for other in external if other.entry_id != entry.entry_id]
    words = _words(entry)
    scores = {other.entry_id: _score(entry, other, open_work, words) for other in others}
    ranked = sorted(
        (other for other in others if scores[other.entry_id] > 0),
        key=lambda other: (
            -scores[other.entry_id],
            other.times.first_seen,
            other.entry_id,
        ),
    )
    if not ranked:
        return []
    # The closest neighbour always stays, even alone over the budget (#1177): the rest fill
    # what is left of it.
    budget = EXIT_SLICE_TOKENS - _FRAME_TOKENS
    selected = [ranked[0]]
    used = _cost(ranked[0], work)
    for other in ranked[1:]:
        cost = _cost(other, work)
        if used + cost > budget:
            continue
        selected.append(other)
        used += cost
    # The exact render can differ from the sum of the lines (a challenge mark): drop from the end.
    while (
        len(selected) > 1
        and estimate_tokens(render_surface(selected, work, work_answers=False)) > EXIT_SLICE_TOKENS
    ):
        selected.pop()
    return selected
