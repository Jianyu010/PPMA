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

from ppma.core.asking import Asks, Cost, now_block
from ppma.core.ingestor import prompts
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
) -> tuple[list[VerbApplication], list[str]]:
    """The applications that point at kept records, their ``record`` indexes remapped.

    An application whose record was dropped (a category nobody registers) is dropped with a note;
    one with no ``record`` argument, or one out of range, passes unchanged for ``apply_verb`` to
    judge.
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
        index = application.args.get("record")
        if isinstance(index, bool) or not isinstance(index, int):
            mapped.append(application)
        elif index in mapping:
            if mapping[index] != index:
                args = dict(application.args)
                args["record"] = mapping[index]
                application = application.model_copy(update={"args": args})
            mapped.append(application)
        elif 0 <= index < len(records):
            notes.append(f"dropped {application.verb}: its record was of an unknown category")
        else:
            mapped.append(application)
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
) -> tuple[Extracted, JurisdictionAnswer, Cost]:
    """One ``ingest.intake`` ask: a user event's records and what they do to memory, together.

    Returns what the two-call path returns: the kept records with their notes, the jurisdiction
    answer (``unplaced`` always empty, rule 12) and the cost of the ask.
    """
    external, internal = surfaces.blocks()
    answer, raw = await asks.json(
        prompts.INTAKE,
        prompts.USER_INTAKE_FRAMING,
        prompts.INTAKE_QUESTION,
        IntakeAnswer,
        context=[
            now_block(now),
            external,
            internal,
            prompts.event_block(message),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        attachments=attachments,
        budget=prompts.INTAKE_BUDGET,
    )
    kept, notes = keep_known(answer.records, categories)
    apply, dropped = _remap(answer.apply, answer.records, kept)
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
