"""The extract stage (spec §6.2, prompts doc §2 and §4): the event's content as records.

Context: ``NOW``, the ``EVENT`` (with attachments) or the ``CHUNK``, for an outcome the
``COMMAND`` it answers, and the full descriptions of the offered categories. No surface. A
non-empty ``other_categories`` naming categories the registry knows and the first pass did not
offer runs one second pass with those (one, never a loop). A record of a category nobody
registers is dropped and noted.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.core.asking import Asks, Cost, now_block
from ppma.core.ingestor import prompts
from ppma.core.ingestor.answers import BatchExtractAnswer, BatchRecord, ExtractAnswer
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import JsonValue
from ppma.core.surface.verb_types import ExtractRecord
from ppma.hyper_agent.ports.ask import Attachment
from ppma_contracts.envelope import Message


@dataclass(frozen=True)
class Extracted:
    """The records extract produced, with what it dropped."""

    records: tuple[ExtractRecord, ...]
    notes: tuple[str, ...]


def keep_known(
    records: Sequence[ExtractRecord], categories: Mapping[str, Category]
) -> tuple[list[ExtractRecord], list[str]]:
    """The records of categories the registry knows, with a note for each dropped one."""
    kept: list[ExtractRecord] = []
    notes: list[str] = []
    for record in records:
        if record.category in categories:
            kept.append(record)
        else:
            notes.append(f"dropped record of unknown category {record.category!r}: {record.text}")
    return kept, notes


_keep_known = keep_known
"""The old name of :func:`keep_known` (#858 renamed it so intake can reuse it)."""


async def run_extract(
    asks: Asks,
    *,
    now: datetime,
    message: Message,
    attachments: Sequence[Attachment],
    offered: Sequence[Category],
    categories: Mapping[str, Category],
    command: Mapping[str, JsonValue] | None = None,
) -> tuple[Extracted, Cost]:
    """``ingest.extract`` over the offered categories, plus one pass on ``other_categories``.

    ``command`` is the command an outcome answers, shown as ``COMMAND``: the framing asks only for
    what the outcome says beyond the command having run (#297), or, for a ``ui.ask``, for what
    the user's answer says.
    """
    cost = Cost()
    framing = prompts.extract_framing(command)
    shown = [] if command is None else [prompts.command_block(command)]
    answer, raw = await asks.json(
        prompts.EXTRACT,
        framing,
        prompts.EXTRACT_QUESTION,
        ExtractAnswer,
        context=[
            now_block(now),
            prompts.event_block(message),
            *shown,
            prompts.categories_block(offered, full=True),
        ],
        attachments=attachments,
        budget=prompts.EXTRACT_BUDGET,
    )
    cost = cost.plus(raw)
    records, notes = keep_known(answer.records, categories)
    offered_names = {category.name for category in offered}
    others = [
        categories[name]
        for name in dict.fromkeys(answer.other_categories)
        if name in categories and name not in offered_names
    ]
    if others:
        second, raw = await asks.json(
            prompts.EXTRACT,
            framing,
            prompts.EXTRACT_QUESTION,
            ExtractAnswer,
            context=[
                now_block(now),
                prompts.event_block(message),
                *shown,
                prompts.categories_block(others, full=True),
            ],
            attachments=attachments,
            budget=prompts.EXTRACT_BUDGET,
        )
        cost = cost.plus(raw)
        more, more_notes = keep_known(second.records, categories)
        records.extend(more)
        notes.extend(more_notes)
        notes.append("second extract pass: " + ", ".join(category.name for category in others))
    return Extracted(tuple(records), tuple(notes)), cost


async def run_batch_extract(
    asks: Asks,
    *,
    now: datetime,
    messages: Sequence[Message],
    attachments: Sequence[Attachment],
    categories: Mapping[str, Category],
) -> tuple[Extracted, Cost]:
    """``ingest.batch_extract`` over the chunk with every category; records name their event."""
    answer, raw = await asks.json(
        prompts.BATCH_EXTRACT,
        prompts.BATCH_EXTRACT_FRAMING,
        prompts.BATCH_EXTRACT_QUESTION,
        BatchExtractAnswer,
        context=[
            now_block(now),
            prompts.chunk_block(messages),
            prompts.categories_block(categories.values(), full=True),
        ],
        attachments=attachments,
        budget=prompts.BATCH_BUDGET,
    )
    known_ids = {message.id for message in messages}
    in_chunk: list[BatchRecord] = []
    notes: list[str] = []
    for record in answer.records:
        if record.event_id in known_ids:
            in_chunk.append(record)
        else:
            notes.append(f"dropped record of an event not in the chunk {record.event_id!r}")
    kept, more_notes = keep_known(in_chunk, categories)
    return Extracted(tuple(kept), (*notes, *more_notes)), Cost().plus(raw)
