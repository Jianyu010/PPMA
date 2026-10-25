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
    referenced: set[str],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    now: datetime,
) -> bool:
    """Whether an old episode can leave the surface without losing a live relationship."""
    if (
        not entry.active
        or entry.category != "episode"
        or entry.tier is not Tier.SITUATION
        or entry.origin is Origin.APP
        or entry.times.last_seen > now - STALE_EPISODE_RETENTION
        or (entry.until is not None and entry.until > now)
        or entry.hold is not None
        or open_work.get(entry.entry_id)
        or entry.links
    ):
        return False
    return entry.entry_id not in referenced


def shrink(surfaces: Surfaces, actor: prim.Actor, *, now: datetime) -> list[str]:
    """Retire overdue situations and stale, unlinked episodes, stalest first."""
    before = surfaces.size()
    referenced = {
        link.to for other in surfaces.entries.values() if other.active for link in other.links
    }
    candidates = sorted(
        (
            (entry, _overdue(entry, surfaces.open_work, now))
            for entry in surfaces.entries.values()
            if _overdue(entry, surfaces.open_work, now)
            or _stale_episode(entry, referenced, surfaces.open_work, now)
        ),
        key=lambda item: (item[0].times.last_seen, item[0].entry_id),
    )
    retired_overdue = 0
    retired_episodes = 0
    for entry, overdue in candidates:
        try:
            prim.retire(surfaces.entries, actor, entry.entry_id, REASON)
        except prim.SurfaceError:
            continue
        if overdue:
            retired_overdue += 1
        else:
            retired_episodes += 1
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
