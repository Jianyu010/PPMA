"""The decide ask's menu reading (#1767, handoff §5): a bounded catalogue plus what it expands.

``command.decide`` read the whole external surface, then (``decide_slice``) the part of it
closest to the wake. Stage A of #1767 moves the choice into the open: the ask carries
``SURFACE_MENU_EXTERNAL`` — one short line per visible entry, its id, category, app and a preview
— beside ``SURFACE_DETAILS_EXTERNAL``, the full text of the few entries the Core expanded for this
wake, with their open work. The model reads a cheap catalogue of the whole space and decides from
the entries it was given in full; the entries it points at without being given are what a later
stage looks up, and later stages validate a proposal against the reading it was made from — an id
the ask names must be one this reading carried. Nothing here spends a model call, asks a second
business question or writes anything (handoff §5.5, A33): it renders what the Core already holds.

What is expanded, in order and deduplicated (handoff §5.1, §5.2):

(a) what decide is wrong without, from ``decide_slice.must``: the entries the wake names and what
    they link to, the entries PPMA has work open on, and the entries that hold work. These are
    packed first and are never dropped or truncated, even when they alone exceed
    ``DETAILS_TOKENS`` (A06): a budget that hides the wake's own entries answers a different
    question than the one that was asked.
(b) one search over the view, ``retrieval.search.search_entries`` with the wake's words and refs,
    bounded by ``SEARCH_MAX_HITS`` — the candidates ``decide_slice`` ranks, from the same code, so
    the menu can never offer an entry the slice would not have considered.
(c) then, while the details budget lasts: the first ``OPTIONAL_PREFETCH_TOP_K`` of those hits, the
    profile tier among the rest (``decide_slice.keep``), and finally only the hits a decision can
    still act on (``decide_slice.due``, the ones expiring soon), in rank order. Every other hit
    stays in the menu. The first candidate whose full text does not fit ends the expansion, so the
    ask never expands an entry just to fill a quota (handoff §5.4) - which is what the remainder of
    the hits used to do, and row ID12 is the measurement of it.

The menu has its own budget (``MENU_TOKENS``) and its own header (handoff §5.3): ``visible_total``
counts every entry this ask could read, ``menu_shown`` what it listed, ``details_shown`` what it
carries in full and ``menu_incomplete`` whether those differ, so a bounded catalogue can never be
read as "the space holds nothing else". A menu line is a hint: it is never evidence of having read
the entry, and ``ReadCoverage`` counts only what the details block renders (handoff §6.1, A09).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.core.asking import Withheld
from ppma.core.commander import decide_slice, prompts
from ppma.core.commander.call import SpaceView
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.labels import (
    Labeller,
    entry_labels,
    entry_sources,
    kept_labels,
    permitted,
    withheld_of,
)
from ppma.core.retrieval.lookup import lookup_entries
from ppma.core.retrieval.search import search_entries
from ppma.core.retrieval.types import (
    MENU_FORMAT,
    OPTIONAL_PREFETCH_TOP_K,
    SEARCH_MAX_HITS,
    DetailsBundle,
    EntryHit,
    EntryQuery,
    EntryView,
    ReadCoverage,
    entry_version,
)
from ppma.core.surface.entry import Entry
from ppma.core.surface.menu import render_menu
from ppma.core.surface.render import OpenWorkItem, entry_line, estimate_tokens
from ppma.hyper_agent.ports.ask import ContextBlock

MENU_TOKENS = 1_500
"""How many estimated tokens of catalogue one reading may carry (handoff §5.4, initial value).

Priced the way the rest of the Core prices text (``render.estimate_tokens``). The menu has its own
budget, separate from the details, because the two buy different things: a catalogue that says how
much it shows is worth more than a longer one that crowds out the entries the wake is about.
"""

DETAILS_TOKENS = decide_slice.DECIDE_SLICE_TOKENS
"""How many estimated tokens of full entries one reading may carry (handoff §5.4).

The decide slice's own budget (#1244), so reading a menu costs what reading a part costs; an entry
the wake makes non-negotiable is packed outside it, exactly as the slice packs it.
"""


@dataclass(frozen=True)
class Reading:
    """The decide ask's surface as one wake reads it: a menu and the entries expanded for it.

    Shaped like ``call.SurfacePart`` and ``asking.Reducible`` on purpose, so the ask, its stamp and
    its one retry with less work unchanged whether decide reads a surface, a part of it, or a menu
    (#447, #1767). ``render`` is that reduction: it re-renders both blocks from the entries whose
    provenance ``allowed`` permits and returns the reading it produced with what it left out — a
    fresh rendering from provenance, never a truncation of text the ask already had.
    """

    blocks: tuple[ContextBlock, ...]
    labels: frozenset[str]
    coverage: ReadCoverage
    render: Callable[[frozenset[str]], tuple["Reading", Withheld]]
    sliced: bool = False
    """Always false, and not because the surface fits: the menu addition tells the model what it is
    not shown (``prompts.DECIDE_MENU_ADDITION``) and the menu's header says how much of the surface
    the catalogue holds, so a menu reading never needs the slice's "you see a part" wording (#1244,
    handoff §5.5)."""
    shown: frozenset[str] = frozenset()
    """The entries whose text this reading carries, by id: every menu line (its preview is the
    entry's own words) and every expanded entry. The ask's stamp covers these (#1244 review F1)."""

    def less(
        self, allowed: frozenset[str]
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        """``Reducible.less``: the blocks from the permitted entries, their labels and what went."""
        reduced, withheld = self.render(allowed)
        return reduced.blocks, reduced.labels, withheld

    def reduced(self, allowed: frozenset[str]) -> tuple["Reading", Withheld]:
        """This reading re-rendered for ``allowed``, with what it left out (handoff §6.1, A17).

        The same rendering ``less`` returns, kept as a reading so a caller can see the coverage a
        retry actually produced: an entry the reduction dropped loses its full text, its digest and
        its menu line, and stays recorded only in the ``Withheld``.
        """
        return self.render(allowed)


def entry_view(space_view: SpaceView) -> EntryView:
    """The authoritative view one reading may read: this space's external entries (handoff §5.1).

    Only the external surface, because decide never read the internal one. An entry the view may not
    read is listed in ``unreadable`` with a short reason, which a lookup reports as ``not_allowed``
    — "it exists and you may not read it", never the misleading "no such entry" (handoff §5.4, A14).
    ``version`` is the newest change among the entries the view does read, so a read set records
    which authority its readings came from, and is ``0`` for a space with no external entry.
    """
    external = {entry.entry_id: entry for entry in space_view.external}
    unreadable = {
        entry.entry_id: ("retired" if not entry.active else "not on the external surface")
        for entry in space_view.entries.values()
        if entry.entry_id not in external
    }
    return EntryView(
        space=space_view.space,
        version=max((entry_version(entry) for entry in space_view.external), default=0),
        entries=external,
        open_work=space_view.open_work,
        unreadable=unreadable,
    )


def reading(space_view: SpaceView, woke_by: WokeBy, *, now: datetime) -> Reading:
    """The menu reading of one wake: the catalogue, what it expands, and what it therefore read.

    No model call and no write: the expansion is decided by ``decide_slice``'s rules and
    ``search_entries``'s ranking, so two identical wakes read identical text (handoff §5.1). The
    caller has already read the space; ``now`` is the wake's instant, used to order the optional
    tail by what a decision can still act on (``decide_slice.due``).
    """
    view = entry_view(space_view)
    must = _must(view, woke_by)
    hits = search_entries(
        _query(woke_by, decide_slice.apps(woke_by, space_view.event_sources)),
        view,
        limit=SEARCH_MAX_HITS,
    )
    bundle = _expand(view, must, hits, now=now)
    visible = view.menu()
    listed = _window(visible, _priority(visible, bundle, hits), details_shown=len(bundle.entries))
    return _compose(
        view,
        visible,
        details=bundle.entries,
        listed=listed,
        digests=bundle.render_digests,
        labeller=space_view.labeller,
    )


def _must(view: EntryView, woke_by: WokeBy) -> tuple[str, ...]:
    """The entries decide is wrong without, in menu order (handoff §5.2, A02).

    ``decide_slice.must`` is the rule, unchanged: the slice and the menu must not disagree about
    what a decision cannot be blind to, or the two representations of one wake would answer
    differently.
    """
    named = decide_slice.named(view.menu(), woke_by)
    return tuple(
        entry.entry_id
        for entry in view.menu()
        if decide_slice.must(entry, named=named, open_work=view.open_work)
    )


def _query(woke_by: WokeBy, apps: Sequence[str]) -> EntryQuery:
    """The wake as a search reads it: its words, every ref, and the app it came in (handoff §5.1).

    A wake ref is a bare id and never says which kind it is, so it is handed in as an entry id, a
    link root and a work id at once and the search resolves each against the view: guessing one kind
    here would lose the others. ``unplaced:`` refs count as ids too, because that is what they name,
    and ``decide_slice.named`` reads them the same way: a search that ignored them would rank the
    entries a rule 12 notice is about below the rest while the expansion carried them first.
    ``item_refs`` and ``gate_ids`` stay empty, because a wake carries no ``(app, item_id)`` pair and
    no gate selection — an app's own item id is only reachable through a handle, and inventing an
    app for it would be a guess about which app numbered the item.
    """
    refs = (*woke_by.plain_refs, *woke_by.newly_unplaced)
    return EntryQuery(
        text=woke_by.text,
        entry_refs=refs,
        link_roots=refs,
        work_refs=refs,
        app=apps[0] if apps else "",
    )


def _expand(
    view: EntryView, must: Sequence[str], hits: Sequence[EntryHit], *, now: datetime
) -> DetailsBundle:
    """The entries to carry in full, in one lookup so the read set and the text agree (§5.2).

    The candidates are tried in priority order and the ones that fit are looked up together, which
    is what makes ``DetailsBundle``'s digests digests of exactly the text the ask then renders.
    """
    chosen: list[str] = []
    cost = 0
    forced = frozenset(must)
    for entry_id in _candidates(view, must, hits, now=now):
        entry = view.find(entry_id)
        if entry is None:  # pragma: no cover - every candidate came from the view
            continue
        price = _price(entry, view.open_work_of(entry_id))
        if entry_id not in forced and cost + price > DETAILS_TOKENS:
            break
        # A must entry is counted, never dropped, even when it alone is over the budget (A06).
        chosen.append(entry_id)
        cost += price
    # Digested as the details block renders them: its open work is a pointer, with the answers
    # carried once in ``OPEN_WORK`` (#2296), so a digest of the answer-bearing line would describe
    # text the ask never sends.
    return lookup_entries(chosen, view, answers=False)


def _candidates(
    view: EntryView, must: Sequence[str], hits: Sequence[EntryHit], *, now: datetime
) -> tuple[str, ...]:
    """Every id worth expanding, best first, deduplicated (handoff §5.1's four steps).

    The must entries, then the top ``OPTIONAL_PREFETCH_TOP_K`` hits, then the profile tier, then the
    remaining hits a decision can still act on (``decide_slice.due``): the order the slice packs in,
    so a budget that runs out loses the weakest candidate and never the wake's own material.

    The tail is that last group and not every hit left over, because this is a list of what is
    *worth* expanding rather than a queue to fill the budget with (handoff §5.2 asks for
    只对少量高相关候选展开全文 / 其余留在 menu, and that 不能为了凑满预算继续展开无关正文; row
    ID12). Returning the whole remainder made the details budget a target instead of a ceiling: a
    page of twenty hits that all matched one word was expanded twenty times over, and the menu's
    ``details_shown`` then reported the entire candidate page as read - the opposite of what the
    section asks. A candidate that does not fit still ends the packing, so this changes what a
    reading chooses, not what it may spend.
    """
    forced = frozenset(must)
    optional = [hit.entry_id for hit in hits if hit.entry_id not in forced]
    prefetched = optional[:OPTIONAL_PREFETCH_TOP_K]
    rest = [entry_id for entry_id in optional if entry_id not in set(prefetched)]
    profile = [
        entry_id
        for entry_id in rest
        if (entry := view.find(entry_id)) is not None and decide_slice.keep(entry)
    ]
    soon = decide_slice.due(view.menu(), now)
    tail = [entry_id for entry_id in rest if entry_id in soon]
    return tuple(dict.fromkeys((*must, *prefetched, *profile, *tail)))


def _price(entry: Entry, open_work: Sequence[OpenWorkItem]) -> int:
    """What one expanded entry costs the details block: the line it renders as (handoff §5.4).

    The block is exactly those lines, so pricing the line is pricing the entry, with one token for
    the separator between lines. One term is not in it: ``render_surface`` adds a ``challenged``
    mark when two carried entries conflict, and the price is taken before the set is known, so a
    reading with a live challenge spends that mark's few tokens over the budget rather than dropping
    an entry to pay for them. The estimate rounds up per line, which is conservative: a reading
    prices itself, and it never spends the difference on an entry the wake did not need.
    """
    return estimate_tokens(entry_line(entry, open_work, answers=False)) + 1


def _priority(
    visible: Sequence[Entry], bundle: DetailsBundle, hits: Sequence[EntryHit]
) -> Sequence[Entry]:
    """The order the window fills: expanded, then hits, then the rest (handoff §5.3).

    This order decides *which* lines a truncated window keeps, not how they read: ``render_menu``
    sorts whatever it is given into creation order, so the two representations of one space sort
    identically. An expanded entry is offered first so a bounded window still carries the entry the
    details beside it expand; the hits follow in rank order, so a truncated window still names what
    the wake's own words found; the remaining entries keep the menu's creation order. Only the count
    is bounded, never the choice of order.
    """
    by_id = {entry.entry_id: entry for entry in visible}
    preferred = (
        *bundle.entry_ids,
        *(hit.entry_id for hit in hits if hit.entry_id not in set(bundle.entry_ids)),
        *(entry.entry_id for entry in visible),
    )
    return [by_id[entry_id] for entry_id in dict.fromkeys(preferred) if entry_id in by_id]


def _window(
    visible: Sequence[Entry], ordered: Sequence[Entry], *, details_shown: int
) -> tuple[Entry, ...]:
    """The menu's lines that fit ``MENU_TOKENS``, taken from the front of ``ordered`` (§5.3, §5.4).

    Rendering all of them is the common case and is only measured once. Otherwise the longest
    prefix that fits is found by bisecting on its length: the cost grows with each line added, so
    the enumeration is monotone and the count can be found without either truncating a rendered
    line (which would be a lie about an entry) or adding a line the budget cannot pay for.
    """

    def fits(count: int) -> bool:
        listed = ordered[:count]
        return (
            estimate_tokens(render_menu(visible, listed=listed, details_shown=details_shown))
            <= MENU_TOKENS
        )

    if fits(len(ordered)):
        return tuple(ordered)
    if not fits(0):
        # Not even the header fits the budget: an empty catalogue that still states the total is
        # the honest answer, and the details block carries what this ask can decide from.
        return ()
    low, high = 0, len(ordered)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return tuple(ordered[:low])


def _compose(
    view: EntryView,
    visible: Sequence[Entry],
    *,
    details: Sequence[Entry],
    listed: Sequence[Entry],
    digests: Mapping[str, str],
    labeller: Labeller,
) -> Reading:
    """The reading: the two blocks, its stamp, and the reduction that re-renders both.

    The labels are worked out eagerly for what the blocks carry, and every entry's labels only on
    the first reduction, so an ask no engine refused pays nothing for the retry it never made
    (#1244 review F5). A reduction re-renders from the permitted entries: it removes the entries it
    may not show from the menu, from the details and from the coverage together, which is what keeps
    a retry's read set honest (handoff §6.1, A17).

    No version is passed in: each block's coverage versions are read off the entries that block
    renders (A20). A mapping handed in beside the entries could disagree with them - an entry listed
    at its old version and expanded at its new one - and a decision would then be taken on a surface
    that never existed together (handoff §6.1).
    """
    shown = frozenset(entry.entry_id for entry in listed) | frozenset(
        entry.entry_id for entry in details
    )
    labels = labeller.sensitivity(entry_sources(view.entries, shown))
    found: dict[str, frozenset[str]] = {}

    def every() -> dict[str, frozenset[str]]:
        if not found:
            found.update(entry_labels(view.entries, labeller))
        return found

    def render(allowed: frozenset[str]) -> tuple[Reading, Withheld]:
        by_entry = every()
        kept = permitted({entry_id: by_entry[entry_id] for entry_id in shown}, allowed)
        kept_details = [entry for entry in details if entry.entry_id in kept]
        kept_listed = [entry for entry in listed if entry.entry_id in kept]
        kept_visible = [entry for entry in visible if by_entry[entry.entry_id] <= allowed]
        blocks, coverage = _blocks(view, kept_visible, kept_details, kept_listed, digests=digests)
        return (
            Reading(
                blocks=blocks,
                labels=kept_labels(kept),
                coverage=coverage,
                render=render,
                shown=frozenset(kept),
            ),
            withheld_of(sorted(shown), by_entry, kept),
        )

    blocks, coverage = _blocks(view, visible, details, listed, digests=digests)
    return Reading(blocks, labels, coverage, render, shown=shown)


def _blocks(
    view: EntryView,
    visible: Sequence[Entry],
    details: Sequence[Entry],
    listed: Sequence[Entry],
    *,
    digests: Mapping[str, str],
) -> tuple[tuple[ContextBlock, ...], ReadCoverage]:
    """The two blocks and what they actually put in front of the model (handoff §6.1).

    Coverage is written from the entries each block carries and nothing else: a menu line is
    recorded as a menu version and never as a full one, so an entry whose preview happens to show
    everything the ask needed is still not read in full (A09). Both maps are read off those entries,
    so an entry carrying a line here and full text there carries one version in both (A20): the two
    blocks of one reading can never describe two versions of the same entry.
    """
    return (
        (
            prompts.menu_block(visible, listed=listed, details_shown=len(details)),
            prompts.details_block(details, view.open_work),
        ),
        ReadCoverage(
            space=view.space,
            format_version=MENU_FORMAT,
            menu_versions={entry.entry_id: entry_version(entry) for entry in listed},
            full_versions={entry.entry_id: entry_version(entry) for entry in details},
            full_render_digests={entry.entry_id: digests[entry.entry_id] for entry in details},
        ),
    )
