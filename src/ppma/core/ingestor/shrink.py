"""The Core's own trim (#835, #953): let go, without a model, of what has run its course.

Whether the ``ingest.trim`` asks failed or answered (a large surface is asked in slices,
``trim_slices``), the Core then retires every situation whose
``until`` has passed and that nothing still holds: it has run its course, and a trim compresses as
much as it can. There is no size to reach (#953: no limit, not even an implied one), so the Core
never retires a situation still in its time, nor anything lasting, to make the surface fit.

It retires only what a trim may (primitives rules 4, 9 and 10), and less: never held work, never an
entry with open work on it. Retiring keeps the entry in history: it lets go of attention, not
truth. Old unlinked episodes also leave attention after 30 days without new evidence. The choice
depends on the entries alone, so a re-apply on fresh entries makes the same one.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface import primitives as prim
from ppma.core.surface.entry import Entry, Origin, Tier
from ppma.core.surface.render import OpenWorkItem

REASON = (
    "its time had passed or its activity retention elapsed when the surface was trimmed; "
    "the Core let it go"
)
STALE_EPISODE_RETENTION = timedelta(days=30)
"""How long an unlinked, unheld episode may stay on the surface without new evidence."""


def _overdue(entry: Entry, open_work: Mapping[str, Sequence[OpenWorkItem]], now: datetime) -> bool:
    """Whether ``entry`` is a situation past its ``until`` that nothing still holds."""
    return (
        entry.active
        and entry.tier is Tier.SITUATION
        and entry.until is not None
        and entry.until <= now
        and entry.hold is None
        and not open_work.get(entry.entry_id)
    )


def _stale_episode(
    entry: Entry,
    live: set[str],
    referenced: Counter[str],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    now: datetime,
) -> bool:
    """Whether an old episode can leave the surface without losing a live relationship.

    A link to an entry that has itself left the surface is history, not a relationship, and does
    not pin the episode (#1279 review F1). ``referenced`` comes from the entries still active
    after this pass's overdue situations left, so one they alone kept does not outlive them
    (#1279 review F3).
    """
    return (
        entry.active
        and entry.category == "episode"
        and entry.tier is Tier.SITUATION
        and entry.origin is not Origin.APP
        and entry.times.last_seen <= now - STALE_EPISODE_RETENTION
        and (entry.until is None or entry.until <= now)
        and entry.hold is None
        and not open_work.get(entry.entry_id)
        and not referenced[entry.entry_id]
        and not any(link.to in live for link in entry.links)
    )


def _retire(surfaces: Surfaces, actor: prim.Actor, entries: Sequence[Entry]) -> int:
    """Retire ``entries`` in order, skip the ones a rule refuses, and count what left."""
    retired = 0
    for entry in entries:
        try:
            prim.retire(surfaces.entries, actor, entry.entry_id, REASON)
        except prim.SurfaceError:
            continue
        retired += 1
    return retired


def shrink(surfaces: Surfaces, actor: prim.Actor, *, now: datetime) -> list[str]:
    """Retire overdue situations, then stale episodes, stalest first."""
    before = surfaces.size()
    overdue = sorted(
        (entry for entry in surfaces.entries.values() if _overdue(entry, surfaces.open_work, now)),
        key=lambda entry: (entry.times.last_seen, entry.entry_id),
    )
    retired_overdue = _retire(surfaces, actor, overdue)
    # A second wave, after the overdue situations left: an episode kept only by a link from one
    # of them loses that link here, and a link to an entry that already left does not pin it.
    live = {entry_id for entry_id, entry in surfaces.entries.items() if entry.active}
    referenced = Counter(
        link.to for entry in surfaces.entries.values() if entry.active for link in entry.links
    )
    stale = sorted(
        (
            entry
            for entry in surfaces.entries.values()
            if _stale_episode(entry, live, referenced, surfaces.open_work, now)
        ),
        key=lambda entry: (entry.times.last_seen, entry.entry_id),
    )
    retired_episodes = _retire(surfaces, actor, stale)
    if not retired_overdue and not retired_episodes:
        return []
    counts = []
    if retired_overdue:
        unit = "situation" if retired_overdue == 1 else "situations"
        counts.append(f"{retired_overdue} overdue {unit}")
    if retired_episodes:
        unit = "episode" if retired_episodes == 1 else "episodes"
        counts.append(f"{retired_episodes} stale {unit}")
    return [f"core trim: retired {' and '.join(counts)}, {before} -> {surfaces.size()}"]
