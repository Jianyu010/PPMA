"""What a Core-side retrieval returns, and what a lookup may read (#1767, from #1403 §4).

Stage A replaces "the request carries the surface" with "the request carries a *menu*": every
visible entry as its id, category, app and a short preview, plus the full text of the few entries
the wake actually needs. The Core does that selection itself before the single ``ask``; no model
call is spent choosing, and no block ever carries the whole surface.

These types are that step's internal boundary (§4.5). They add no HTTP route, no MCP tool
and no HyperAgent port: the Core picks, the Core renders, the model reads what it was given.

The design of record is #1403 §4; the section numbers below are the 2026-10-27 Core thin-surface
handoff's (§4.5 for these types, §5.4 for the limits, §6.1 for a read set).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from ppma.core.surface.entry import Entry
from ppma.core.surface.menu import MENU_FORMAT, PREVIEW_CHARS
from ppma.core.surface.render import OpenWorkItem

__all__ = [
    "MAX_LINK_HOPS",
    "MENU_FORMAT",
    "OPTIONAL_PREFETCH_TOP_K",
    "PREVIEW_CHARS",
    "SEARCH_MAX_HITS",
    "DetailsBundle",
    "EntryHit",
    "EntryQuery",
    "EntryView",
    "MatchReason",
    "ReadCoverage",
    "entry_version",
]

SEARCH_MAX_HITS = 20
"""How many optional candidate IDs one search may return (handoff §5.4, initial value).

Must-read IDs are protected separately: they are not candidates, so a limit here can never drop
one, and this number never bounds what the wake names.
"""

OPTIONAL_PREFETCH_TOP_K = 3
"""How many optional candidates may be expanded to full text before the first ask (§5.4).

Separate from ``SEARCH_MAX_HITS`` on purpose: search may return many short candidates while only a
few are worth their full text. Zero is a legitimate value for a wake that needs no expansion.
"""

MAX_LINK_HOPS = 1
"""How far along an entry's links a lookup follows to find what it must read (handoff §5.4).

One hop today, as the decide slice already does: the item a waking entry is about is part of what
the wake says. A conflict or correction relation that decides correctness must not fall outside
it, which is why the hop is a rule here and not a search parameter.
"""


def entry_version(entry: Entry) -> int:
    """The entry's version for this request: its last change, in microseconds since the epoch.

    ``last_changed`` moves when the entry's own content moves — the claim, a link, ``until``, a
    handle, a hold — and not when evidence merely arrives, which stamps ``last_seen``; so hearing
    the same fact again does not make a reading stale, while a corrected claim does. Two renders of
    the same version are the same text, and a version recorded in a read set can be compared to what
    a later render would produce. Whole microseconds, computed without a float: a value near 1.7e15
    would lose its last digits.
    """
    delta = entry.times.last_changed - datetime(1970, 1, 1, tzinfo=UTC)
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000) + delta.microseconds


class MatchReason(StrEnum):
    """Why an entry is in a search result. A hit keeps every reason it matched by (#1767 §5.1).

    The order is the four-step priority a search works in: an exact entry id (1), an app-namespaced
    item id or handle mapped to its active entry (2), a context that points at the entry — a
    skeleton or entry link, open work hanging on it, the ids the ingest gate already chose (3) —
    then lexical closeness over the full claim and data (4). The three step-3 reasons are one tier:
    they are listed apart so a reader can tell where a hit came from, and a caller that expands
    only its strongest few still needs them to sort after steps 1 and 2.
    """

    ENTRY_ID = "entry_id"
    HANDLE = "handle"
    LINK = "link"
    OPEN_WORK = "open_work"
    GATE_SELECTED = "gate_selected"
    LEXICAL = "lexical"


@dataclass(frozen=True)
class EntryQuery:
    """What a search is looking for, with each kind of reference kept apart (handoff §4.5).

    ``text`` is the wake's own words; ``entry_refs`` are real entry IDs the wake named;
    ``item_refs`` are ``(app, item_id)`` pairs, namespaced because two apps number their items
    independently; ``link_roots`` are entries whose links to follow. Keeping them apart is what
    lets a search answer "the wake named this entry" differently from "this entry shares a word",
    and lets an app's item id be matched only inside that app.

    The rest are the signals of §5.1's third step, each given to the search rather than guessed:
    ``work_refs`` are command, dispatch or plan ids the wake names, whose entries are what the
    request is already about; ``gate_ids`` are entries the ingest gate itself selected, which the
    Core may only take when the running chain really has them (never by calling the gate again);
    ``app`` is the app the wake came in, which only boosts the ranking, never filters.
    """

    text: str = ""
    entry_refs: tuple[str, ...] = ()
    item_refs: tuple[tuple[str, str], ...] = ()
    link_roots: tuple[str, ...] = ()
    work_refs: tuple[str, ...] = ()
    gate_ids: tuple[str, ...] = ()
    app: str = ""

    @property
    def empty(self) -> bool:
        """Whether this query asks for nothing: no text, no reference of any kind."""
        return not (
            self.text.strip()
            or self.entry_refs
            or self.item_refs
            or self.link_roots
            or self.work_refs
            or self.gate_ids
        )


@dataclass(frozen=True)
class EntryView:
    """The authoritative, permitted view one request may read (handoff §4.5).

    ``entries`` is what this ask is allowed to see — already filtered for the space, clearance and
    the surface split by whoever built it — so a lookup cannot widen its own scope by naming a
    different space key, a file path or a query. ``version`` is the view's own version, carried so
    a read set can say which authority its readings came from.

    ``unreadable`` is what the builder knows exists but this view may not read, mapped to why
    (another space, below the clearance, not on a surface). It is how a lookup can say "not
    allowed" instead of the misleading "no such entry", and it stays a mapping the builder fills
    on purpose: a view never carries an index of everything it excludes.
    """

    space: str
    version: int
    entries: Mapping[str, Entry]
    open_work: Mapping[str, Sequence[OpenWorkItem]] = field(default_factory=dict)
    unreadable: Mapping[str, str] = field(default_factory=dict)

    def find(self, entry_id: str) -> Entry | None:
        """The entry, when this view may read it."""
        return self.entries.get(entry_id)

    def menu(self) -> tuple[Entry, ...]:
        """Every visible entry in the menu's own order: creation order, then id.

        The same order ``render_surface`` uses, so a menu line and a rendered entry sort
        identically and a reader can compare the two representations of one space.
        """
        return tuple(sorted(self.entries.values(), key=lambda e: (e.times.first_seen, e.entry_id)))

    def open_work_of(self, entry_id: str) -> tuple[OpenWorkItem, ...]:
        """The commands, dispatches and plans hanging on one entry."""
        return tuple(self.open_work.get(entry_id, ()))


@dataclass(frozen=True)
class EntryHit:
    """One search result: where to look, never the text itself (handoff §4.5).

    A hit names the entry, its version and why it matched. It deliberately carries no body: the
    whole point of the split is that a model sees many short IDs and asks for the few full entries
    it needs, so a search that returned text would be the surface again under a new name. A derived
    index may only propose candidates (its snippet is never body text): before a hit is returned,
    the authoritative view must confirm the entry exists, is active, and is at the version named.
    """

    entry_id: str
    version: int
    reasons: tuple[MatchReason, ...]
    score: int | None = None
    """The lexical score, when ``LEXICAL`` is one of the reasons; ``None`` for exact matches."""

    @property
    def strongest(self) -> MatchReason:
        """The strongest reason this hit matched by."""
        return self.reasons[0]


@dataclass(frozen=True)
class DetailsBundle:
    """The full entries a lookup was asked for, and what became of the ones it could not give.

    ``entries`` is in the requested order, deduplicated. The three refusal lists are kept apart
    because they mean different things: ``missing`` (this view holds no such entry at all),
    ``not_allowed`` (it exists and this view may not read it — another space, below clearance, not
    on a surface) and ``stale`` (the caller named a version that is no longer current; the entry
    comes back at its current one, because current text is what the caller can reason on). A lookup
    never substitutes a similarly-named entry for one that is absent; guessing here is how a
    decision gets made on the wrong object.
    """

    entries: tuple[Entry, ...] = ()
    missing: tuple[str, ...] = ()
    not_allowed: tuple[str, ...] = ()
    stale: tuple[str, ...] = ()
    render_digests: Mapping[str, str] = field(default_factory=dict)
    """A digest per returned entry, of exactly the text rendered for this request, so a read set
    can say *what* was read and a later render can be compared to it."""

    @property
    def entry_ids(self) -> tuple[str, ...]:
        """The IDs actually returned, in request order."""
        return tuple(entry.entry_id for entry in self.entries)

    def versions(self) -> Mapping[str, int]:
        """The version of every returned entry."""
        return {entry.entry_id: entry_version(entry) for entry in self.entries}


@dataclass(frozen=True)
class ReadCoverage:
    """What one request actually put in front of the model (handoff §6.1).

    Built from the blocks *actually rendered and used* for an answer, never from an initial
    candidate list: a menu line is a pointer and does not count as having read the entry, an entry
    dropped by clearance reduction loses its full coverage too, and an entry that appeared earlier
    in the engine's history is not read this time. The model's own claim of having read something
    is not evidence and is never consulted.
    """

    space: str
    format_version: str
    menu_versions: Mapping[str, int] = field(default_factory=dict)
    full_versions: Mapping[str, int] = field(default_factory=dict)
    full_render_digests: Mapping[str, str] = field(default_factory=dict)

    def read_in_full(self, entry_id: str) -> bool:
        """Whether this request carried ``entry_id``'s full text (not just a menu line)."""
        return entry_id in self.full_versions

    def covers(self, entry_id: str, version: int) -> bool:
        """Whether this request carried that entry *at that version*."""
        return self.full_versions.get(entry_id) == version

    def without(self, entry_ids: Sequence[str]) -> "ReadCoverage":
        """This coverage minus the entries a reduction removed (handoff §6.1).

        The menu line goes with the full text: a clearance reduction re-renders both blocks from
        the permitted entries, so an entry it drops is neither named nor read, and the retry's read
        set never claims otherwise (A17).
        """
        dropped = set(entry_ids)
        return ReadCoverage(
            space=self.space,
            format_version=self.format_version,
            menu_versions={k: v for k, v in self.menu_versions.items() if k not in dropped},
            full_versions={k: v for k, v in self.full_versions.items() if k not in dropped},
            full_render_digests={
                k: v for k, v in self.full_render_digests.items() if k not in dropped
            },
        )
