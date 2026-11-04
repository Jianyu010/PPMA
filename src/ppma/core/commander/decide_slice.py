"""The decide ask's surface slice (#1244): the wake's part of the surface, under a budget.

``command.decide`` reads what PPMA should do about what just changed, and it used to read the
whole external surface on every wake: on the owner's install ~244k tokens as the Core counts them
(381k at the peak), ~100 wakes an hour, half of all uncached input, and above the model's 272k
default window, so every decide paid the long-context rate (PPMA#1244). The wake is about a few
entries; re-reading the rest of the user's world to decide what to do next buys nothing that the
entries below do not buy. Like the gate's (#950), the stages that create entries' (#1114) and the
exit check's (#1169) slices, this one is picked with no model, by ``closeness``'s ranking.

What decide is wrong without comes first, outside any share (:func:`must`): the entries the wake
names (a changed entry, an answered work's, an unplaced one), the entries they link to (one
hop: the item a waking entry is about is part of what the wake says), the entries PPMA has work
open on (the commands, dispatches and plans a decision settles) and the entries that hold work
(ADR-0039, whose holder rules decide applies). The durable ``profile`` tier comes next, within
half the slice at most (:func:`keep`), so a long tier cannot crowd out the entries the wake
touches. Everything else is ranked by ``closeness``: the ids the wake names, its text, the apps
its events came in, and the entries expiring within ``NEAR_UNTIL`` — the ones a wake can act on
before the exit check is told about them.

The slice is taken from the **external** surface only: decide never read the internal one, and
its ``SURFACE_EXTERNAL`` block is the one block it carries. A surface within
``DECIDE_SLICE_TOKENS`` is read whole, through the stable layout when the Core has one (#677), so
a small space, a replay cassette and every existing test ask exactly what they asked before; a
sliced ask is told it sees a part (``prompts.DECIDE_SLICE_ADDITION``), and a refused ask is
retried once from the permitted entries, still under the same budget (#447).
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta

from ppma.core.commander import prompts
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.labels import Labeller
from ppma.core.ingestor import closeness
from ppma.core.ingestor.surfaces import SurfacePart, Surfaces, Thresholds
from ppma.core.surface.entry import Entry, EventSource, Tier
from ppma.core.surface.render import OpenWorkItem
from ppma.hyper_agent.ports.ask import ContextBlock

DECIDE_SLICE_TOKENS = 6_000
"""How many estimated tokens of entries a decide ask may carry (#1244).

A 6K soft view leaves room for tools, wake evidence, output and the native model's
conservative admission estimate (#1672). This budget is Core-owned and identical for API/local
peers. Named and linked entries, holders and open work are complete even when they exceed it;
HyperAgent must use a fitting engine rather than silently losing that evidence.
"""

NEAR_UNTIL = timedelta(hours=24)
"""An entry expiring within this window scores as if the wake named it (:func:`queries`).

A situation's ``until`` is when it is expected to leave the surfaces, and the exit check asks
about it once it has (§9). A wake is the chance to act before that: the entries about to expire
are the ones a decision can still do something about. A day, like the exit check's own horizon
(``exit_check.RECHECK``); they are scored, never forced, so a space full of expiring entries
cannot push out the entries the wake names.
"""

Work = Mapping[str, Sequence[OpenWorkItem]]


def surface(external: Sequence[Entry], open_work: Work) -> Surfaces:
    """The external surface as the working copy the slice is picked from.

    It holds only the external entries, so the split cannot move one and a selection is exactly
    a slice of the block decide carries. The thresholds default to ``0.0``: every entry here is
    already at or above its category's threshold — that is what put it on the external surface —
    and ``closeness`` re-splits only what it is given.
    """
    return Surfaces(
        {entry.entry_id: entry for entry in external},
        open_work,
        Thresholds({}, 0.0),
    )


def blocks(
    external: Sequence[Entry], internal: Sequence[Entry], open_work: Work
) -> tuple[ContextBlock, ...]:
    """The decide ask's blocks for a selection: ``SURFACE_EXTERNAL`` only. The slice never holds
    an internal entry (``surface`` above), so ``internal`` is always empty and rendered by
    nothing. The per-entry open work is a pointer: the ask's ``OPEN_WORK`` block carries each
    record's answer once, and a record about hundreds of entries must not repeat it (#2296)."""
    return (prompts.surface_block(external, open_work, work_answers=False),)


def named(external: Sequence[Entry], woke_by: WokeBy) -> frozenset[str]:
    """The entries decide must not be blind to: the ones the wake names and what they link to.

    The wake's refs name changed entries, the work an answer settled and the entries an unplaced
    notice is about; a plan or timer ref names no entry and is simply not found. One hop along
    their links follows too: a waking entry's links are the item it is about, and acting on it
    while the entry it is bound to is out of view is what a decision must not do.
    """
    entries = {entry.entry_id: entry for entry in external}
    ids = set(woke_by.plain_refs) | set(woke_by.newly_unplaced)
    reached = {
        link.to
        for entry_id in ids
        if (entry := entries.get(entry_id)) is not None
        for link in entry.links
    }
    return frozenset(ids | reached)


def apps(woke_by: WokeBy, sources: Iterable[EventSource]) -> tuple[str, ...]:
    """The apps the wake's events came in: the ``from:`` refs and the waking events' sources.

    An entry of one of them scores higher, so a wake on an app's event still reaches what that
    app's events are about (#508: an app no user sees names none).
    """
    return tuple(
        dict.fromkeys((*woke_by.event_apps, *(source.app for source in sources if source.app)))
    )


def due(external: Sequence[Entry], now: datetime) -> frozenset[str]:
    """The entries expiring between ``now`` and ``now + NEAR_UNTIL``: scored like the ones the
    wake names (:func:`queries`), since a decision can still act on them before the exit check
    asks (§9).

    An entry already past its ``until`` is not one of them (review F3): it is what the ingest's
    shrink retires and the exit check asks about directly, and a space's stale situations would
    otherwise keep scoring high for as long as they sit on the surface, crowding out the entries
    the wake touches that nothing else reads.
    """
    return frozenset(
        entry.entry_id
        for entry in external
        if entry.until is not None and now <= entry.until <= now + NEAR_UNTIL
    )


def queries(
    woke_by: WokeBy, apps: Sequence[str], *, soon: Iterable[str] = ()
) -> tuple[closeness.Query, ...]:
    """What the wake is about, as the ranking reads it.

    One query for the wake: every ref as an id (an entry, a handle's item, a link target, a work
    or plan id) and its text as words. Then one per app the waking events came in, so the entries
    of that app score even where no word is shared. ``soon`` names the entries about to expire.
    """
    ids = frozenset(woke_by.refs) | frozenset(woke_by.newly_unplaced) | frozenset(soon)
    words = closeness.content_words((woke_by.text, *woke_by.refs))
    return (
        closeness.Query(words, ids),
        *(closeness.Query(words, ids, app) for app in dict.fromkeys(apps)),
    )


def must(entry: Entry, *, named: frozenset[str], open_work: Work) -> bool:
    """Whether decide is wrong without ``entry``, whatever the words say.

    The entries the wake names and what they link to; the entries PPMA has work open on (a
    command's outcome or a reply may settle it, and a decision that cannot see the work repeats
    it); and the entries that hold work, whose holder rules decide applies (ADR-0039). Packed
    before everything and outside the profile's share, as the stages that create entries pack
    theirs (#1114): a long profile tier must never evict one (#1244).
    """
    return entry.entry_id in named or bool(open_work.get(entry.entry_id)) or entry.hold is not None


def keep(entry: Entry) -> bool:
    """Whether decide should see ``entry`` whatever the words say: the durable ``profile`` tier,
    which speaks to what lasts and shapes what PPMA does. Within half the budget, so a long
    profile tier cannot crowd out the entries the wake touches (#1114, review F4)."""
    return entry.tier is Tier.PROFILE


def part(
    external: Sequence[Entry],
    open_work: Work,
    labeller: Labeller,
    woke_by: WokeBy,
    *,
    event_apps: Sequence[str],
    now: datetime,
    size: int | None = None,
) -> SurfacePart:
    """The slice decide reads, as a reducible part (#447) retried under the same budget.

    The caller has found the surface past ``DECIDE_SLICE_TOKENS`` (``size`` is its measurement,
    when it took one): this picks the part and renders it plain — a view that differs per wake
    has no stable base to cache, which is the point of slicing it (#677). ``event_apps`` is
    :func:`apps`' answer, worked out by the caller for the waking events it holds. The profile
    tier is packed within half the budget, ahead of the closest others, and the entries about to
    expire score like the ones the wake names (:func:`due`).
    """
    found = surface(external, open_work)
    measured = found.size(work_answers=False) if size is None else size
    forced = named(external, woke_by)
    return closeness.part(
        found,
        labeller,
        queries(woke_by, event_apps, soon=due(external, now)),
        budget=DECIDE_SLICE_TOKENS,
        must=lambda entry: must(entry, named=forced, open_work=open_work),
        keep=keep,
        size=measured,
        render=blocks,
        work_answers=False,
    )
