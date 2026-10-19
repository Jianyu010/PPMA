"""The jurisdiction stage (spec §6.3, prompts doc §3, §4 and §7): what the records do to memory.

Context: ``NOW``, both surfaces, the ``EVENT`` (summary) or the ``CHUNK`` (summary), the
``RECORDS``, the ``VERBS`` and the ``CATEGORIES``. The answer is a list of verb applications and
the deviations noticed; applying them is ``applying.apply_all``'s job. The trimming pass asks
the same shape with its own framing and no records (prompts doc §7).
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from ppma.core.asking import Asks, Cost, json_block, now_block
from ppma.core.ingestor import prompts
from ppma.core.ingestor.answers import JurisdictionAnswer
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface.categories import Category
from ppma.core.surface.verb_types import ExtractRecord, Verb
from ppma.hyper_agent.ports.ask import ContextBlock
from ppma_contracts.envelope import Message


async def run_jurisdiction(
    asks: Asks,
    *,
    now: datetime,
    message: Message,
    summary: str,
    records: Sequence[ExtractRecord],
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.jurisdiction`` ask over the event's records and both surfaces."""
    external, internal = surfaces.blocks()
    answer, raw = await asks.json(
        prompts.JURISDICTION,
        prompts.jurisdiction_framing(message),
        prompts.JURISDICTION_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            external,
            internal,
            prompts.event_summary_block(message, summary),
            prompts.records_block(records),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        budget=prompts.JURISDICTION_BUDGET,
    )
    return answer, Cost().plus(raw)


def chunk_summary_block(messages: Sequence[Message]) -> ContextBlock:
    """``CHUNK`` as batch jurisdiction sees it: each event's id, type, app and time, no payload."""
    return json_block(
        "CHUNK",
        [
            {
                "id": message.id,
                "type": message.type,
                "source": message.source.app,
                "occurred_at": message.occurred_at.isoformat(),
            }
            for message in messages
        ],
    )


async def run_batch_jurisdiction(
    asks: Asks,
    *,
    now: datetime,
    messages: Sequence[Message],
    records: Sequence[ExtractRecord],
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.batch_jurisdiction`` ask over the chunk's records and both surfaces."""
    external, internal = surfaces.blocks()
    answer, raw = await asks.json(
        prompts.BATCH_JURISDICTION,
        prompts.BATCH_JURISDICTION_FRAMING,
        prompts.JURISDICTION_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            external,
            internal,
            chunk_summary_block(messages),
            prompts.records_block(records),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
    )
    return answer, Cost().plus(raw)


async def run_trim(
    asks: Asks,
    *,
    now: datetime,
    measured: int,
    threshold: int,
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.trim`` ask: both surfaces, the verbs, the size and the threshold."""
    external, internal = surfaces.blocks()
    answer, raw = await asks.json(
        prompts.TRIM,
        prompts.TRIM_FRAMING,
        prompts.TRIM_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            external,
            internal,
            prompts.verbs_block(verbs.values()),
            prompts.size_block(measured, threshold),
        ],
    )
    return answer, Cost().plus(raw)
