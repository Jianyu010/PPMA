"""Which entries are close to an ask (#950, #1114, #1244): the ranking every surface slice shares.

The gate (:mod:`ppma.core.ingestor.gate_slice`), the stages that create entries
(:mod:`ppma.core.ingestor.jurisdiction_slice`) and the decide ask
(:mod:`ppma.core.commander.decide_slice`) read a part of the surface rather than all of it. The
part is chosen here, with no model, by one deterministic score: shared content words and ids
between the ask and an entry's claim, the same app, links and held or open work naming the ask's
own ids. An event ask names what its event is about (:func:`queries`); the decide ask names what
woke it. Each stage passes its own budget and its own weighting; the ranking is the same, so an
entry the gate would consider can never surprise the stage that writes.

The blocks are rendered with the same ``surface_blocks`` the whole-surface path uses, so the
external/internal split and the sensitivity labels of the blocks are exactly as before; a stage
that carries only one surface renders its own (``select``'s ``render``).
"""

import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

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

Blocks = Callable[[Sequence[Entry], Sequence[Entry], Work], tuple[ContextBlock, ...]]
"""How a slice renders: the gate and the stages render both surfaces, the decide ask only the
external one it carries (#1244)."""

Must = Callable[[Entry], bool]
"""The entries the ask cannot be right without, packed before everything and uncapped: the work
PPMA has open on an entry and the entries that hold work (ADR-0039). There are only ever a few,
and a record that cannot see one duplicates it or leaves the work unsettled, so no share of the
budget may push them out (#1114, review F6)."""

Keep = Callable[[Entry], bool]
"""The entries the ask should see whatever the words say, within half the budget at most: the
durable ``profile`` tier. Packed after ``Must`` and before the closest others, so word-sharing
cannot push them out and a long tier cannot crowd out the entries the ask is about (#1114,
review F1, F4)."""

_KEPT_SHARE = 2
"""The kept entries may take this fraction of a slice's budget at most (#1114, review F4).

The rest stays for the entries the ask is about. Without it a kept set that alone fills the
budget — a space whose durable ``profile`` tier is long enough — would leave the model with
nothing but profile entries, and it would create the entry a record needs instead of reaching the
one that exists: the duplicates the slice is there to prevent. The ``Must`` entries are outside
the share: they are few, and a long profile tier must not evict them (#1114, review F6).
"""


@dataclass(frozen=True, slots=True)
class Query:
    """What an ask is about, as the ranking reads it: content words, ids and the app it came in.

    An event ask makes one per event, and one for the records it is about (:func:`queries`); the
    decide ask makes one for what woke it and one per app the waking events came in (#1244), so an
    entry of that app still scores.
    """

    tokens: frozenset[str]
    """``content_words`` of the text the ask is about."""
    ids: frozenset[str] = frozenset()
    """Every id it names: an entry, a handle's item, a link target, a work or plan id."""
    app: str = ""
    """The app it came in from, if any: an entry of the same app scores higher."""


def queries(messages: Sequence[Message], about: Sequence[str] = ()) -> tuple[Query, ...]:
    """The queries a burst of events and the records the ask is about make (#1114).

    The records score like another event: an entry the event's payload never names is still found
    through the record that names it. ``about`` is their text — category, claim and data — not
    their JSON field names.
    """
    wanted = [
        Query(_event_tokens(message), _event_ids(message), message.source.app)
        for message in messages
    ]
    if about:
        wanted.append(Query(content_words(about), frozenset(about)))
    return tuple(wanted)


def strings(value: object) -> Iterable[str]:
    """Every string in a JSON value, mapping keys included: field names carry meaning."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            if isinstance(key, str):
                yield key
            yield from strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from strings(child)


def content_words(texts: Iterable[str]) -> frozenset[str]:
    """Content words and ids of ``texts``: case/width folded, filler and short words dropped.

    A contraction or possessive counts as its stem (``it's`` → ``it``, ``john's`` → ``john``;
    a typographic apostrophe reads as a plain one), so a shared ``don't`` is the filler ``do``,
    not a content word, while ``john's`` still matches ``john``. Shared with the exit check's
    slice (``commander.exit_slice``, #1177)."""
    found: set[str] = set()
    for text in texts:
        folded = unicodedata.normalize("NFKC", text).replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
        folded = folded.casefold()
        for word in _WORD.findall(folded):
            stem = _CONTRACTION.sub("", word)
            if len(stem) >= _MIN_WORD and stem not in _FILLER:
                found.add(stem)
    return frozenset(found)


def _event_tokens(message: Message) -> frozenset[str]:
    """What the event talks about: its type, app and payload text (keys and values)."""
    return content_words((message.type, message.source.app, *strings(message.payload)))


def _event_ids(message: Message) -> frozenset[str]:
    """The ids the event names: its own id and every payload string (links, threads, work)."""
    return frozenset((message.id, *strings(message.payload)))


def named_ids(messages: Sequence[Message], about: Sequence[str] = ()) -> frozenset[str]:
    """Every id the ask names: each event's own id and payload strings, and the records' text
    (``about``), which carries the ids they name. A stage reads it to decide which entries it
    is wrong without (#1114, review F10)."""
    return frozenset(about) | frozenset(
        text for message in messages for text in (message.id, *strings(message.payload))
    )


def entry_tokens(entry: Entry) -> frozenset[str]:
    """What an entry talks about: its category, claim text and claim data, and the containers
    its handles name (ADR-0046): an item another app filed under "Errands" is about that name
    too, and an event or record that says it shares the word (#1114, review F10).

    The menu search reads an entry's words through this too (#1767): one tokenisation, so the
    candidate a search ranks and the slice the gate picks never disagree about what an entry is
    about. It covers the whole claim and data, never the menu's short preview."""
    return content_words(
        (
            entry.category,
            entry.claim.text,
            *strings(entry.claim.data),
            *(handle.container for handle in entry.handles if handle.container),
        )
    )


def score_entry(
    entry: Entry,
    words: frozenset[str],
    tokens: frozenset[str],
    ids: frozenset[str],
    app: str,
    work: Sequence[tuple[str, frozenset[str]]],
) -> int:
    """A deterministic closeness score: shared words and ids, app, links, held and open work.

    ``words`` is ``entry_tokens(entry)`` and ``work`` the entry's open work as ``(id, title
    words)``, both given: a burst scores one entry against every event, and reading the entry's
    words or its open work's again per event would cost more than the ranking (#1114, review F9).

    The menu search calls this for its lexical step (#1767 §5.1 step 4) rather than keeping a
    second notion of closeness: a candidate ranking that drifted from this one would let the menu
    offer an entry the gate would never have picked.
    """
    points = 2 * len(words & tokens)
    if entry.source_app is not None and entry.source_app == app:
        points += 3
    if entry.entry_id in ids:
        points += 4
    if any(handle.item_id in ids for handle in entry.handles):
        points += 4  # an item another app names is the entry that holds its handle (ADR-0046)
    if any(link.to in ids for link in entry.links):
        points += 3
    if entry.hold is not None and entry.hold.work in ids:
        points += 3
    for work_id, title in work:
        if work_id in ids:
            points += 3
        if title & tokens:
            points += 2
    return points


def _line_tokens(entry: Entry, open_work: Work, work_answers: bool = True) -> int:
    """An entry's rendered token cost (+1 for its separator), the counter the size check uses.

    ``work_answers`` matches the rendering the caller will carry: a decide slice renders its open
    work as a pointer and leaves the answers to ``OPEN_WORK`` (#2296), so its budget is measured
    on exactly those lines."""
    line = json.dumps(
        render_entry(entry, open_work.get(entry.entry_id, ()), work_answers=work_answers),
        ensure_ascii=False,
    )
    return estimate_tokens(line) + 1


def _ranked(surfaces: Surfaces, wanted: Sequence[Query]) -> list[Entry]:
    """The active entries the ask may read, closest first (#950, #1114).

    An entry's score is its best score over the ask's queries: a burst must see what **any** of
    its events comes near, and summing would let several vague matches outrank one exact one.
    Ties go to the entry first seen, then to the id, so the same input always gives the same
    order. Which entries a stage packs before the rest is ``select``'s, not the ranking's.
    """
    shown = [
        entry
        for entry in surfaces.entries.values()
        if on_surface(entry, surfaces.open_work.get(entry.entry_id, ()))
    ]
    words = {entry.entry_id: entry_tokens(entry) for entry in shown}
    work = {
        entry_id: tuple((item.id, content_words((item.title,))) for item in items)
        for entry_id, items in surfaces.open_work.items()
    }

    def closeness(entry: Entry) -> int:
        entry_work = work.get(entry.entry_id, ())
        return max(
            (
                score_entry(
                    entry, words[entry.entry_id], query.tokens, query.ids, query.app, entry_work
                )
                for query in wanted
            ),
            default=0,
        )

    order = sorted(
        shown,
        key=lambda entry: (
            -closeness(entry),
            entry.times.first_seen,
            entry.entry_id,
        ),
    )
    return order


def _split(
    surfaces: Surfaces,
    selected: Sequence[Entry],
    budget: int,
    required: frozenset[str] = frozenset(),
    *,
    work_answers: bool = True,
) -> tuple[list[Entry], list[Entry]]:
    """The selected entries by surface, trimmed until the exact measure fits the budget.

    The closest entry always stays, even alone over the budget: an ask never reads nothing."""
    while True:
        external = [entry for entry in selected if surfaces.is_external(entry)]
        internal = [entry for entry in selected if not surfaces.is_external(entry)]
        measured = measure(
            render_surface(external, surfaces.open_work, work_answers=work_answers),
            render_surface(internal, surfaces.open_work, work_answers=work_answers),
        )
        if measured <= budget or len(selected) <= 1:
            return external, internal
        removable = next(
            (
                index
                for index in range(len(selected) - 1, -1, -1)
                if selected[index].entry_id not in required
            ),
            None,
        )
        if removable is None:
            return external, internal
        selected = [*selected[:removable], *selected[removable + 1 :]]


def select(
    surfaces: Surfaces,
    wanted: Sequence[Query],
    *,
    budget: int,
    must: Must | None = None,
    keep: Keep | None = None,
    size: int | None = None,
    work_answers: bool = True,
) -> tuple[list[Entry], list[Entry]]:
    """The entries closest to the ask, under ``budget``, split ``(external, internal)``.

    ``wanted`` is what the ask is about (:func:`queries` for an event, the wake for decide).
    ``must`` names the entries the ask cannot be right without and they are packed first,
    uncapped; ``keep`` names the ones it should see whatever the words say, and they get half the
    budget at most, ahead of the closest entries; whatever is over the share is packed last, with
    what is left (review F4, F6). ``size`` is the surface's measured size when the caller has it:
    measuring renders the whole surface, so a stage measures once (review F8).
    """
    if (surfaces.size(work_answers=work_answers) if size is None else size) <= budget:
        return surfaces.split()  # the whole surface fits: nothing to choose (review F1)
    available = budget - _FRAME_TOKENS
    closest = _ranked(surfaces, wanted)
    first = [entry for entry in closest if must is not None and must(entry)]
    firsts = {entry.entry_id for entry in first}
    shared = [
        entry
        for entry in closest
        if entry.entry_id not in firsts and keep is not None and keep(entry)
    ]
    rests = firsts | {entry.entry_id for entry in shared}
    rest = [entry for entry in closest if entry.entry_id not in rests]
    selected: list[Entry] = []
    taken: set[str] = set()
    used = 0
    held = 0
    for entry in first:  # the entries without which the ask is wrong: they come before the share
        cost = _line_tokens(entry, surfaces.open_work, work_answers)
        selected.append(entry)
        taken.add(entry.entry_id)
        used += cost
    for entry in shared:  # the entries it should see, within its share of the budget
        cost = _line_tokens(entry, surfaces.open_work, work_answers)
        if held + cost <= available // _KEPT_SHARE and used + cost <= available:
            selected.append(entry)
            taken.add(entry.entry_id)
            used += cost
            held += cost
    for entry in rest:  # the entries the ask is about, with the half the kept ones leave
        cost = _line_tokens(entry, surfaces.open_work, work_answers)
        if used + cost <= available:
            selected.append(entry)
            taken.add(entry.entry_id)
            used += cost
    for entry in shared:  # a kept entry over the share still gets what is left
        if entry.entry_id in taken:
            continue
        cost = _line_tokens(entry, surfaces.open_work, work_answers)
        if used + cost <= available:
            selected.append(entry)
            taken.add(entry.entry_id)
            used += cost
    if not selected and closest:  # every entry is over the budget: keep the closest (review F3)
        selected = [closest[0]]
    return _split(surfaces, selected, budget, frozenset(firsts), work_answers=work_answers)


def part(
    surfaces: Surfaces,
    labeller: Labeller,
    wanted: Sequence[Query],
    *,
    budget: int,
    must: Must | None = None,
    keep: Keep | None = None,
    size: int | None = None,
    render: Blocks = surface_blocks,
    work_answers: bool = True,
) -> SurfacePart:
    """The slice as a reducible part (#447): on a retry the slice is chosen again from the
    permitted entries, still under the same budget, never from the whole surface.

    ``labels`` covers every active entry and its links, the slice or not: a label the slice does
    not carry is still one the Core can drop by reducing the surface. A surface that fits the
    budget is no slice, and says so, though it is still rendered plain: a caller that wants the
    stable layout for a whole surface asks ``Surfaces.part`` instead (#677). ``size`` is the
    measurement the caller already took, which the part carries so the stage need not render the
    surface again for its resistance framing (#1114, review F8). ``render`` is how the selected
    entries become blocks: both surfaces for the gate and the stages, the one decide carries for
    the Commander (#1244). ``work_answers`` is how those blocks show each entry's open work, and the
    slice is measured on exactly that: decide renders a pointer and leaves the answers to its
    ``OPEN_WORK`` block (#2296), while the gate and the stages show them.
    """
    measured = surfaces.size(work_answers=work_answers) if size is None else size
    external, internal = select(
        surfaces,
        wanted,
        budget=budget,
        must=must,
        keep=keep,
        size=measured,
        work_answers=work_answers,
    )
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
        external_kept, internal_kept = reduced.split()
        blocks = render(external_kept, internal_kept, reduced.open_work)
        # Measured on the blocks already rendered: a permitted surface that fits is shown whole,
        # and rendering it again only to learn that is the cost this slice exists to avoid
        # (#1114, review F11).
        size = sum(estimate_tokens(block.content) for block in blocks)
        if size > budget:
            external_kept, internal_kept = select(
                reduced,
                wanted,
                budget=budget,
                must=must,
                keep=keep,
                size=size,
                work_answers=work_answers,
            )
            blocks = render(external_kept, internal_kept, reduced.open_work)
        return (
            blocks,
            kept_labels(kept),
            withheld_of(shown, every(), kept),
        )

    return SurfacePart(
        surfaces,
        render(external, internal, surfaces.open_work),
        labels,
        less,
        sliced=measured > budget,
        size=measured,
        shown=frozenset(shown),
    )
