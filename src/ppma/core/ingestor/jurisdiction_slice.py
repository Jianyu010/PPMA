"""The surface slice the stages that create entries read (#1114, after #950).

Jurisdiction, burst jurisdiction, batch jurisdiction and the one-ask intake each decide what a
record does to the surface — reinforce an entry, change one, or create one — and each used to
carry **both whole surfaces**. On the owner's install that was the difference between a bounded
ask and a 497k-token one (PPMA#1114): the trim pass keeps the surface near its threshold, and the
threshold ratchets up with the surface, so a whole-surface grower is never bounded by anything the
stage controls.

These asks read the part of the surface closest to what they judge instead: the ranking is
``closeness``'s (the gate's, #950), with entries added that a record may have no word in common
with yet still has to reach — the work PPMA has open on an entry, the entries that hold work
(ADR-0039), and the durable ``profile`` tier. A surface that fits the budget is shown whole, so a
small space, a replay cassette and a test surface read exactly what they read before.
"""

from collections.abc import Sequence
from datetime import datetime

from ppma.core.flow.labels import Labeller
from ppma.core.ingestor import closeness
from ppma.core.ingestor.surfaces import SurfacePart, Surfaces
from ppma.core.surface.entry import Entry, Tier
from ppma_contracts.envelope import Message

JURISDICTION_SLICE_TOKENS = 32_000
"""How many estimated tokens of entries these asks may carry, both blocks together (#1114).

Eight times the gate's slice and twice a trim slice: the gate judges one event's noise, while
these asks must find the entry a record belongs to, and an entry they cannot see is one the model
may duplicate. The answer is bounded by ``RECORDS``, not by the slice, so the slice can be larger
than a trim's without lengthening the answer. Live on 2026-10-22 these asks averaged 163-227k
input tokens each (PPMA#1114, PPMA#1244); a 32k slice is one they can carry without the surface
deciding their cost.
"""

_WORK = 4
"""Points for an entry PPMA has work open on: a command's outcome or a reply may settle it (the
same weight the gate gives a link naming the event)."""

_HELD = 4
"""Points for an entry that holds work (ADR-0039): a claim or release names it, whatever the
record's words."""

_PROFILE = 4
"""Points for the durable tier: a record that matches nothing else still speaks to what lasts."""


def _weight(surfaces: Surfaces, entry: Entry) -> int:
    """What these asks count beyond closeness: the entries no record's words may point at."""
    points = 0
    if surfaces.open_work.get(entry.entry_id):
        points += _WORK
    if entry.hold is not None:
        points += _HELD
    if entry.tier is Tier.PROFILE:
        points += _PROFILE
    return points


def part(
    surfaces: Surfaces,
    labeller: Labeller,
    messages: Sequence[Message],
    *,
    now: datetime,
    task: str,
) -> SurfacePart:
    """The part these asks read, as a reducible part (#447).

    A surface within the budget is the whole surface, rendered exactly as before — through the
    stable layout when the Core wires one (#677) — so a small space, a replay cassette and a test
    surface ask what they always asked. Only a surface past ``JURISDICTION_SLICE_TOKENS`` is
    sliced; its blocks are rendered plain, like the gate's slice, because a view that differs per
    event has no stable base to cache. A refused ask is retried once from the permitted entries,
    still under the same budget.
    """
    if surfaces.size() <= JURISDICTION_SLICE_TOKENS:
        return surfaces.part(labeller, now=now, task=task)
    return closeness.part(
        surfaces,
        labeller,
        messages,
        budget=JURISDICTION_SLICE_TOKENS,
        weight=lambda entry: _weight(surfaces, entry),
    )
