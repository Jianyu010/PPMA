"""Slicing a trim (spec §10, #953): one ``ingest.trim`` ask never carries more than a budget.

The surface has no size limit, so a trim that showed it whole in one ask would, on a large enough
surface, always run out of time (#835). When both surfaces together exceed ``TRIM_SLICE_TOKENS``
the active entries are cut into slices that each fit: grouped by category, so merges within a
category stay possible; whole categories packed into slices in name order; a category too large
for one slice split in ``last_seen`` order, least recently seen first. An entry larger than the
budget alone is a slice of its own. The budget bounds one ask, never the surface.

Pure: the choice depends on the entries and their open work alone.
"""

import json
from collections.abc import Mapping, Sequence

from ppma.core.surface.entry import Entry
from ppma.core.surface.render import OpenWorkItem, estimate_tokens, on_surface, render_entry

TRIM_SLICE_TOKENS = 16_000
"""The most rendered surface one ``ingest.trim`` ask carries, in estimated tokens. A trim's
answer grows with what it sees: live on Codex (``gpt-6-luna``, 2026-10-22) a 32k slice answered
with 13-22k output tokens at about 180 tokens/s, and the slices whose answer passed 120 s timed
out (#1148); half the slice halves the answer."""

TRIM_CONCURRENCY = 4
"""How many slice asks of one trim run at a time."""

TRIM_PASS_SECONDS = 240.0
"""The wall time one whole trimming pass may take (#1148 F1). The pass runs in the commit's
post-entry hooks, inside the space's ingest lock, so a user's event waits for it: every ask gets
at most what is left of this, and a slice not yet asked when it runs out is noted as failed (the
trigger stays and the pass retries after ``TRIM_RETRY``, starting at the first slice it never
asked, so the tail is reached on a later pass; #1158 F2). It is the lock hold a trim had before
#1148 (two waves of 120 s asks); at 16k slices a large surface needs more waves than fit, and the
retries rotate through them."""


def entry_tokens(entry: Entry, open_work: Mapping[str, Sequence[OpenWorkItem]]) -> int:
    """One entry's rendered line in estimated tokens, with its separator."""
    line = json.dumps(render_entry(entry, open_work.get(entry.entry_id, ())), ensure_ascii=False)
    return estimate_tokens(line) + 1


def _pack(items: Sequence[tuple[str, int]], budget: int, slices: list[list[str]], used: int) -> int:
    """Append ``items`` (id, cost) to ``slices``, opening a new slice when one would overflow;
    the tokens the last slice now holds."""
    for entry_id, cost in items:
        if slices[-1] and used + cost > budget:
            slices.append([])
            used = 0
        slices[-1].append(entry_id)
        used += cost
    return used


def slice_ids(
    entries: Mapping[str, Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    *,
    budget: int = TRIM_SLICE_TOKENS,
) -> list[list[str]]:
    """The ids of the entries on a surface (``on_surface``) in slices of at most ``budget``
    tokens each (one over-budget entry excepted); a single slice when they all fit."""
    by_category: dict[str, list[Entry]] = {}
    for entry in entries.values():
        if on_surface(entry, open_work.get(entry.entry_id, ())):
            by_category.setdefault(entry.category, []).append(entry)
    slices: list[list[str]] = [[]]
    used = 0
    for category in sorted(by_category):
        members = sorted(
            by_category[category], key=lambda entry: (entry.times.last_seen, entry.entry_id)
        )
        costed = [(entry.entry_id, entry_tokens(entry, open_work)) for entry in members]
        total = sum(cost for _, cost in costed)
        if slices[-1] and total <= budget and used + total > budget:
            # A whole category that fits a slice is never cut in two: it opens the next one.
            slices.append([])
            used = 0
        used = _pack(costed, budget, slices, used)
    return [ids for ids in slices if ids]
