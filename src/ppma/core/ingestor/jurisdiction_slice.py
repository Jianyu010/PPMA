"""The surface slice the stages that create entries read (#1114, after #950).

Jurisdiction, burst jurisdiction, batch jurisdiction and the one-ask intake each decide what a
record does to the surface — reinforce an entry, change one, or create one — and each used to
carry **both whole surfaces**. On the owner's install that was the difference between a bounded
ask and a 497k-token one (PPMA#1114): the trim pass keeps the surface near its threshold, and the
threshold ratchets up with the surface, so a whole-surface grower is never bounded by anything the
stage controls.

These asks read the part of the surface closest to what they judge instead: the ranking is
``closeness``'s (the gate's, #950), scored against the extracted records as well as the events,
with the entries a record may have no word in common with yet still has to reach packed first —
the work PPMA has open on an entry, the entries that hold work (ADR-0039) and the durable
``profile`` tier — but over half the slice at most, so a long profile tier cannot crowd out the
entries the records name. A surface that fits the budget is shown whole, so a small space, a
replay cassette and a test surface read exactly what they read before.
"""

from collections.abc import Iterable, Sequence
from datetime import datetime

from ppma.core.flow.labels import Labeller
from ppma.core.ingestor import closeness
from ppma.core.ingestor.surfaces import SurfacePart, Surfaces
from ppma.core.surface.entry import Entry, Tier
from ppma.core.surface.verb_types import ExtractRecord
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


def _must_show(surfaces: Surfaces, entry: Entry) -> bool:
    """Whether these asks must see ``entry`` whatever the events and records say.

    A command's outcome or a reply may settle the work on an entry; a claim or a release names
    the entry that holds work (ADR-0039); the durable tier speaks to what lasts, so a record that
    matches nothing else still answers to it. Packed first, not merely weighted: enough
    word-sharing entries would otherwise fill the budget ahead of them. They take half the slice
    at most, so a long profile tier cannot fill it ahead of the entries the records name
    (#1114, review F1, F4).
    """
    return (
        bool(surfaces.open_work.get(entry.entry_id))
        or entry.hold is not None
        or entry.tier is Tier.PROFILE
    )


def _about(records: Iterable[ExtractRecord]) -> list[str]:
    """What the ask is about besides the events: each record's category, text and data.

    The record's fields, not ``model_dump()``: its keys are every record's field names, so
    ``category``, ``text``, ``data`` or ``asserted`` would score like a shared word and match any
    entry that happens to use one (#1114, review F5). The data's own keys stay: they name things.
    """
    return [
        text
        for record in records
        for text in (record.category, record.text, *closeness.strings(record.data))
    ]


def part(
    surfaces: Surfaces,
    labeller: Labeller,
    messages: Sequence[Message],
    *,
    records: Iterable[ExtractRecord] = (),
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
        keep=lambda entry: _must_show(surfaces, entry),
        about=_about(records),
    )
