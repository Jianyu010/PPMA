"""The one-call intake of a user's own event (spec §6.2a, #858).

A ``user.*`` event that answers no command and resumes from no gate checkpoint is asked once —
``ingest.intake`` — for its records and what they do to memory, where any other event is asked
``ingest.extract`` and then ``ingest.jurisdiction``. Context: ``NOW``, both surfaces, the
``EVENT`` (with its attachments), the ``VERBS`` and the ``CATEGORIES``; there is no ``RECORDS``
block, because a verb's ``record`` argument indexes the answer's own ``records`` list. Records of
a category nobody registers are dropped as extract drops them; each application's ``record``
index is remapped to the kept list, and an application whose record was dropped is dropped with
a note. The answer has no ``unplaced`` (rule 12): the user's own words are never a response PPMA
must place.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from ppma.core.asking import Asks, Cost, Reduction, now_block
from ppma.core.ingestor import answer_schema, prompts
from ppma.core.ingestor.answers import IntakeAnswer, JurisdictionAnswer
from ppma.core.ingestor.extract import Extracted, keep_known
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface.categories import Category
from ppma.core.surface.verb_types import ExtractRecord, Verb, VerbApplication
from ppma.hyper_agent.ports.ask import Attachment
from ppma_contracts.envelope import Message


def _remap(
    applications: Sequence[VerbApplication],
    records: Sequence[ExtractRecord],
    kept: Sequence[ExtractRecord],
    verbs: Mapping[str, Verb],
) -> tuple[list[VerbApplication], list[str]]:
    """Remap record-typed arguments by each registered verb's specs, not their names.

    An application whose referenced record was dropped is dropped with a note; wrong types,
    out-of-range indices and unknown verbs pass unchanged for ``apply_verb`` to judge.
    """
    mapping: dict[int, int] = {}
    position = 0
    for source, record in enumerate(records):
        if position < len(kept) and kept[position] is record:
            mapping[source] = position
            position += 1
    mapped: list[VerbApplication] = []
    notes: list[str] = []
    for application in applications:
        verb = verbs.get(application.verb)
        if verb is None:
            mapped.append(application)  # unknown verb: let apply_verb reject it
            continue
        args = dict(application.args)
        removed = False
        for spec in verb.args:
            if spec.type != "record":
                continue
            index = args.get(spec.name)
            if isinstance(index, bool) or not isinstance(index, int):
                continue  # let normal binding validation reject it
            if index in mapping:
                args[spec.name] = mapping[index]
            elif 0 <= index < len(records):
                notes.append(f"dropped {application.verb}: its record was of an unknown category")
                removed = True
                break
        if not removed:
            mapped.append(
                application.model_copy(update={"args": args})
                if args != application.args
                else application
            )
    return mapped, notes


async def run_intake(
    asks: Asks,
    *,
    now: datetime,
    message: Message,
    attachments: Sequence[Attachment],
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    reduction: Reduction,
) -> tuple[Extracted, JurisdictionAnswer, Cost]:
    """One ``ingest.intake`` ask: a user event's records and what they do to memory, together.

    Returns what the two-call path returns: the kept records with their notes, the jurisdiction
    answer (``unplaced`` always empty, rule 12) and the cost of the ask. ``reduction`` is the
    ask's surface slice (#1114) and fixed labels (#447).
    """
    answer, raw = await asks.json(
        prompts.INTAKE,
        prompts.resisted(
            prompts.with_slice(prompts.USER_INTAKE_FRAMING, reduction.part.sliced),
            surfaces.resistance(),
        ),
        prompts.INTAKE_QUESTION,
        IntakeAnswer,
        # No ``records=``: the list a verb indexes is this answer's own ``records``, so its length
        # is not known before the ask and a schema ``maximum`` cannot describe it (#858, #2017).
        # The bound is applied where the index meets the list — ``bind_args`` refuses a record
        # outside ``answer.records``, and ``apply_verb`` turns that into a dropped application.
        schema=answer_schema.schema(IntakeAnswer, verbs.values()),
        context=[
            now_block(now),
            *reduction.part.blocks,
            prompts.event_block(message),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        attachments=attachments,
        budget=prompts.INTAKE_BUDGET,
        reduction=reduction,
    )
    kept, notes = keep_known(answer.records, categories)
    apply, dropped = _remap(answer.apply, answer.records, kept, verbs)
    notes.extend(dropped)
    others = [name for name in dict.fromkeys(answer.other_categories) if name in categories]
    if others:
        # Every registered category was offered already (a user event skips the gate): a note
        # only, never extract's second pass.
        notes.append("other categories: " + ", ".join(others))
    for name in dict.fromkeys(answer.other_categories):
        if name not in categories:
            notes.append(f"dropped other category {name!r}: not registered")
    return (
        Extracted(tuple(kept), tuple(notes)),
        JurisdictionAnswer(apply=apply, deviations=answer.deviations, unplaced=[]),
        Cost().plus(raw),
    )
