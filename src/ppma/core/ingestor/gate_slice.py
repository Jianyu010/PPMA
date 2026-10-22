"""The gate's surface slice (#950): the entries closest to the event, under a token budget.

The gate only decides noise versus digest and which categories, yet it used to read both whole
surfaces. On a busy space that is most of its input tokens, and the cost grows with events times
surface size. This module picks, with no model, the entries most likely to matter to the event and
renders them with the same ``surface_blocks`` the whole-surface path uses, so the external/internal
split and the sensitivity labels of the blocks are exactly as before.

Closeness is deterministic and cheap: shared words and ids between the event and an entry's claim,
the same source app, links and held or open work naming the event's own ids. The ranked entries are
added while the rendered slice stays under ``GATE_SLICE_TOKENS``; a surface small enough to fit is
returned whole, so replay cassettes and small spaces see no change. The same event and entries
always give the same slice.
"""

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from ppma.core.asking import Withheld
from ppma.core.flow.labels import (
    Labeller,
    active_sources,
    entry_labels,
    kept_labels,
    permitted,
    withheld_of,
)
from ppma.core.ingestor.prompts import surface_blocks
from ppma.core.ingestor.surfaces import SurfacePart, Surfaces
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import (
    OpenWorkItem,
    estimate_tokens,
    on_surface,
    render_entry,
    render_surface,
)
from ppma.core.surface.size import measure
from ppma.hyper_agent.ports.ask import ContextBlock
from ppma_contracts.envelope import Message

GATE_SLICE_TOKENS = 4000
"""How many estimated tokens of entries the gate's slice may carry, both blocks together.

Counted like the surface-size check (``surface.size.measure``/``render.estimate_tokens``:
``ceil(chars / 4)``), a small, named starting budget (#950). The gate reads just these entries
instead of both whole surfaces, so its input cost stops growing with the whole surface.
"""

_FRAME_TOKENS = 4
"""Reserve for the ``[]`` wrappers and the joins, so the additive budget never overshoots."""

_MIN_WORD = 3
"""Shorter words carry too little to be a closeness signal (the, a, id, …)."""

_FILLER_WORDS = (
    "a about after again against all also always an and any are as at be because been before "
    "being between both but by can cannot could did does during each even ever every few for from "
    "had has have her here him his how i in into is it its just many may me might more most much "
    "must my never nor not now of off often on once only or other our out over own per please "
    "ppma said same says shall she should since so some still such than that the their them then "
    "there these they this those through to told too under until upon user via was we were what "
    "when where which while who whom whose why will with within without would yet you your"
)
_FILLER = frozenset(_FILLER_WORDS.split())
"""Words that carry grammar, not a claim (#1187): articles, pronouns, auxiliaries, modals,
negations, prepositions, conjunctions, determiners, degree and time adverbs. A word shared
between an event and an entry must name a thing, or it admits unrelated entries ("has" matched
"Package has not arrived" to every "Note has no deadline")."""

_WORD = re.compile(r"[\w']+", re.UNICODE)

_CONTRACTION = re.compile(r"n't$|'s$|'m$|'re$|'ve$|'ll$|'d$|'$")
"""The ending a contraction or possessive carries: ``don't`` → ``do``, ``john's`` → ``john``."""

Work = Mapping[str, Sequence[OpenWorkItem]]


def _strings(value: object) -> Iterable[str]:
    """Every string in a JSON value, mapping keys included: field names carry meaning."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            if isinstance(key, str):
                yield key
            yield from _strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _strings(child)


def content_words(texts: Iterable[str]) -> frozenset[str]:
    """Content words and ids of ``texts``: case/width folded, filler and short words dropped.

    A contraction or possessive counts as its stem (``it's`` → ``it``, ``john's`` → ``john``;
    a typographic apostrophe reads as a plain one), so a shared ``don't`` is the filler ``do``,
    not a content word, while ``john's`` still matches ``john``. Shared with the exit check's
    slice (``commander.exit_slice``, #1177)."""
    found: set[str] = set()
    for text in texts:
        folded = unicodedata.normalize("NFKC", text).replace("\u2019", "'").casefold()
        for word in _WORD.findall(folded):
            stem = _CONTRACTION.sub("", word)
            if len(stem) >= _MIN_WORD and stem not in _FILLER:
                found.add(stem)
    return frozenset(found)


def _event_tokens(message: Message) -> frozenset[str]:
    """What the event talks about: its type, app and payload text (keys and values)."""
    return content_words((message.type, message.source.app, *_strings(message.payload)))


def _event_ids(message: Message) -> frozenset[str]:
    """The ids the event names: its own id and every payload string (links, threads, work)."""
    return frozenset((message.id, *_strings(message.payload)))


def _entry_tokens(entry: Entry) -> frozenset[str]:
    """What an entry talks about: its category, claim text and claim data."""
    return content_words((entry.category, entry.claim.text, *_strings(entry.claim.data)))


def _score(
    entry: Entry,
    event_tokens: frozenset[str],
    event_ids: frozenset[str],
    event_app: str,
    open_work: Work,
) -> int:
    """A deterministic closeness score: shared words and ids, app, links, held and open work."""
    score = 2 * len(_entry_tokens(entry) & event_tokens)
    if entry.source_app is not None and entry.source_app == event_app:
        score += 3
    if entry.entry_id in event_ids:
        score += 4
    if any(link.to in event_ids for link in entry.links):
        score += 3
    if entry.hold is not None and entry.hold.work in event_ids:
        score += 3
    for item in open_work.get(entry.entry_id, ()):
        if item.id in event_ids:
            score += 3
        if content_words((item.title,)) & event_tokens:
            score += 2
    return score


def _cost(entry: Entry, open_work: Work) -> int:
    """An entry's rendered token cost (+1 for its separator), the counter the size check uses."""
    line = json.dumps(render_entry(entry, open_work.get(entry.entry_id, ())), ensure_ascii=False)
    return estimate_tokens(line) + 1


def _split(surfaces: Surfaces, selected: Sequence[Entry]) -> tuple[list[Entry], list[Entry]]:
    """The selected entries by surface, trimmed until the exact measure fits the budget.

    The closest entry always stays, even alone over the budget: the gate never reads nothing."""
    while True:
        external = [entry for entry in selected if surfaces.is_external(entry)]
        internal = [entry for entry in selected if not surfaces.is_external(entry)]
        measured = measure(
            render_surface(external, surfaces.open_work),
            render_surface(internal, surfaces.open_work),
        )
        if measured <= GATE_SLICE_TOKENS or len(selected) <= 1:
            return external, internal
        selected = selected[:-1]  # the last selected is the lowest-ranked: drop it first


def select(surfaces: Surfaces, message: Message) -> tuple[list[Entry], list[Entry]]:
    """The entries closest to the event, under the budget, split ``(external, internal)``."""
    if surfaces.size() <= GATE_SLICE_TOKENS:
        return surfaces.split()  # the whole surface fits: nothing to choose (review F1)
    event_tokens = _event_tokens(message)
    event_ids = _event_ids(message)
    event_app = message.source.app
    ranked = sorted(
        (
            entry
            for entry in surfaces.entries.values()
            if on_surface(entry, surfaces.open_work.get(entry.entry_id, ()))
        ),
        key=lambda entry: (
            -_score(entry, event_tokens, event_ids, event_app, surfaces.open_work),
            entry.times.first_seen,
            entry.entry_id,
        ),
    )
    budget = GATE_SLICE_TOKENS - _FRAME_TOKENS
    selected: list[Entry] = []
    used = 0
    for entry in ranked:
        cost = _cost(entry, surfaces.open_work)
        if used + cost > budget:
            continue
        selected.append(entry)
        used += cost
    if not selected and ranked:  # every entry is over the budget: keep the closest (review F3)
        selected = [ranked[0]]
    return _split(surfaces, selected)


def blocks(surfaces: Surfaces, message: Message) -> tuple[ContextBlock, ContextBlock]:
    """``SURFACE_EXTERNAL`` and ``SURFACE_INTERNAL`` for the gate: the slice, same rendering."""
    external, internal = select(surfaces, message)
    return surface_blocks(external, internal, surfaces.open_work)


def part(surfaces: Surfaces, labeller: Labeller, message: Message) -> SurfacePart:
    """The gate's slice as a reducible part (#447): on a retry the slice is chosen again from
    the permitted entries, still under the same budget, never from the whole surface.

    ``labels`` covers every active entry and its links, the slice or not: that is what the
    gate's stamp adds (``Runner.surface_labels``), so a label the slice does not carry is still
    one the Core can drop by reducing the surface.
    """
    external, internal = select(surfaces, message)
    shown = tuple(entry.entry_id for entry in (*external, *internal))
    labels = labeller.sensitivity(active_sources(surfaces.entries))
    # Worked out on the first ``less`` only: an ask no engine refused pays nothing (review F5).
    found: dict[str, frozenset[str]] = {}

    def every() -> dict[str, frozenset[str]]:
        if not found:
            found.update(entry_labels(surfaces.entries, labeller))
        return found

    def less(
        allowed: frozenset[str],
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        kept = permitted(every(), allowed)
        entries = {entry_id: surfaces.entries[entry_id] for entry_id in kept}
        reduced = replace(surfaces, entries=entries)
        external_kept, internal_kept = select(reduced, message)
        return (
            surface_blocks(external_kept, internal_kept, reduced.open_work),
            kept_labels(kept),
            withheld_of(shown, every(), kept),
        )

    return SurfacePart(
        surfaces, surface_blocks(external, internal, surfaces.open_work), labels, less
    )
