"""The Core's own trim (#835): bring oversize surfaces down without a model.

The ``ingest.trim`` ask carries both surfaces whole, so the larger they grow the more surely it
runs out of time, and an untrimmed surface makes every later ask slower still. When that ask
fails, or its answer leaves the surfaces over their limit, the Core lets go of the stalest
entries it may retire until the surfaces fit ``FALLBACK_TARGET`` of the threshold.

It retires only what a trim may (primitives rules 4 and 9), and less: any situation, then a
profile ``episode`` PPMA extracted or inferred; never what the user or an app stated as lasting,
never another lasting record, never held work, never an entry with open work on it. Situations
whose ``until`` has passed go first, then situations, then those episodes, each stalest
(``last_seen``) first. Retiring keeps the entry in history: it lets go of attention, not truth.
The order depends on the entries alone, so a re-apply on fresh entries makes the same choice.
"""

import json
import math
from collections.abc import Mapping, Sequence
from datetime import datetime

from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface import primitives as prim
from ppma.core.surface.entry import Entry, Origin, Tier
from ppma.core.surface.render import OpenWorkItem, render_entry

FALLBACK_TARGET = 0.9
"""The share of the threshold the Core trims down to, so the next commit does not trim again."""

EPISODE = "episode"
REASON = "the surface was over its size limit; the Core let go of the stalest entries first"


def _rank(
    entry: Entry, open_work: Mapping[str, Sequence[OpenWorkItem]], now: datetime
) -> tuple[int, datetime, str] | None:
    """Where ``entry`` falls in the order of retirement, or None when the Core keeps it."""
    if not entry.active or entry.hold is not None or open_work.get(entry.entry_id):
        return None
    if entry.tier is Tier.SITUATION:
        overdue = entry.until is not None and entry.until <= now
        return (0 if overdue else 1, entry.times.last_seen, entry.entry_id)
    lasting = entry.origin in (Origin.USER, Origin.APP)
    if entry.category == EPISODE and not lasting:
        return (2, entry.times.last_seen, entry.entry_id)
    return None


def _chars(entry: Entry, open_work: Mapping[str, Sequence[OpenWorkItem]]) -> int:
    """The characters ``entry`` adds to its rendered surface: its line and the separator."""
    line = json.dumps(render_entry(entry, open_work.get(entry.entry_id, ())), ensure_ascii=False)
    return len(line) + 2


def shrink(surfaces: Surfaces, actor: prim.Actor, *, threshold: int, now: datetime) -> list[str]:
    """Retire the stalest retirable entries until ``surfaces`` fit; the rationale lines."""
    before = surfaces.size()
    if before <= threshold:
        return []
    target = math.floor(threshold * FALLBACK_TARGET)
    external, internal = surfaces.split()
    on_external = {entry.entry_id for entry in external}
    chars = {
        True: sum(_chars(entry, surfaces.open_work) for entry in external),
        False: sum(_chars(entry, surfaces.open_work) for entry in internal),
    }
    ranked = sorted(
        (
            (rank, entry)
            for entry in (*external, *internal)
            if (rank := _rank(entry, surfaces.open_work, now)) is not None
        ),
        key=lambda pair: pair[0],
    )
    retired: list[str] = []
    for _, entry in ranked:
        if math.ceil(chars[True] / 4) + math.ceil(chars[False] / 4) <= target:
            break
        try:
            prim.retire(surfaces.entries, actor, entry.entry_id, REASON)
        except prim.SurfaceError:
            continue
        chars[entry.entry_id in on_external] -= _chars(entry, surfaces.open_work)
        retired.append(entry.entry_id)
    after = surfaces.size()
    lines = [f"core trim: retired {len(retired)} entries, {before} -> {after} tokens"]
    if after > threshold:
        lines.append(
            f"core trim: still over the {threshold} threshold; the rest is held work or lasting"
        )
    return lines
