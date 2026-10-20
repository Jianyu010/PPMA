"""The Core's own trim (#835, #953): let go, without a model, of what has run its course.

The ``ingest.trim`` ask carries both surfaces whole, so the larger they grow the more surely it
runs out of time. Whether the ask failed or answered, the Core then retires every situation whose
``until`` has passed and that nothing still holds: it has run its course, and a trim compresses as
much as it can. There is no size to reach (#953: no limit, not even an implied one), so the Core
never retires a situation still in its time, nor anything lasting, to make the surface fit.

It retires only what a trim may (primitives rules 4 and 9), and less: never held work, never an
entry with open work on it. Retiring keeps the entry in history: it lets go of attention, not
truth. The choice depends on the entries alone, so a re-apply on fresh entries makes the same one.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface import primitives as prim
from ppma.core.surface.entry import Entry, Tier
from ppma.core.surface.render import OpenWorkItem

REASON = "its time had passed when the surface was trimmed; the Core let it go"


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


def shrink(surfaces: Surfaces, actor: prim.Actor, *, now: datetime) -> list[str]:
    """Retire every overdue situation, stalest first; the rationale lines."""
    before = surfaces.size()
    overdue = sorted(
        (entry for entry in surfaces.entries.values() if _overdue(entry, surfaces.open_work, now)),
        key=lambda entry: (entry.times.last_seen, entry.entry_id),
    )
    retired: list[str] = []
    for entry in overdue:
        try:
            prim.retire(surfaces.entries, actor, entry.entry_id, REASON)
        except prim.SurfaceError:
            continue
        retired.append(entry.entry_id)
    if not retired:
        return []
    return [f"core trim: retired {len(retired)} overdue situations, {before} -> {surfaces.size()}"]
