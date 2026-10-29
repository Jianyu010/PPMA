"""The jurisdiction stage (spec §6.3, prompts doc §3, §4 and §7): what the records do to memory.

Context: ``NOW``, the surface slice closest to them (#1114, ``jurisdiction_slice``), the ``EVENT``
(summary) or the ``CHUNK`` (summary), the ``RECORDS``, the ``VERBS`` and the ``CATEGORIES``. The
answer is a list of verb applications and the deviations noticed; applying them is
``applying.apply_all``'s job. The trimming pass asks the same shape with its own framing and no
records (prompts doc §7).
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from ppma.core.asking import Asks, Cost, Reduction, json_block, now_block
from ppma.core.ingestor import prompts
from ppma.core.ingestor.answers import BurstJurisdictionAnswer, JurisdictionAnswer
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
    reduction: Reduction,
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.jurisdiction`` ask over the event's records and the surface slice.

    ``reduction`` is the ask's slice (#1114) and its fixed labels: a refusal over the surface is
    retried once from the permitted entries (#447).
    """
    level = surfaces.resistance()
    answer, raw = await asks.json(
        prompts.JURISDICTION,
        prompts.resisted(
            prompts.with_slice(prompts.jurisdiction_framing(message), reduction.part.sliced),
            level,
        ),
        prompts.JURISDICTION_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            *reduction.part.blocks,
            prompts.event_summary_block(message, summary),
            prompts.records_block(records),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        budget=prompts.JURISDICTION_BUDGET,
        reduction=reduction,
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


def burst_events_block(messages: Sequence[Message], summaries: Sequence[str]) -> ContextBlock:
    """``EVENTS`` as burst jurisdiction sees it: ``CHUNK``'s fields plus each event's gate
    summary, in the order the events happened (#859, prompts doc §3a)."""
    return json_block(
        "EVENTS",
        [
            {
                "id": message.id,
                "type": message.type,
                "source": message.source.app,
                "occurred_at": message.occurred_at.isoformat(),
                "summary": summary,
            }
            for message, summary in zip(messages, summaries, strict=True)
        ],
    )


async def run_burst_jurisdiction(
    asks: Asks,
    *,
    now: datetime,
    messages: Sequence[Message],
    summaries: Sequence[str],
    records: Sequence[ExtractRecord],
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    reduction: Reduction,
) -> tuple[BurstJurisdictionAnswer, Cost]:
    """One ``ingest.burst_jurisdiction`` ask over a burst's records and the surface slice (#859).

    ``records`` are indexed across the whole burst and each names its ``event_id``; the answer's
    ``unplaced`` is per event too. A permanent failure propagates to the facade, which judges
    each member alone on today's path. ``reduction`` is the ask's slice, picked for every event
    of the burst (#1114), and its fixed labels (#447).
    """
    level = surfaces.resistance()
    answer, raw = await asks.json(
        prompts.BURST_JURISDICTION,
        prompts.resisted(
            prompts.with_slice(prompts.BURST_JURISDICTION_FRAMING, reduction.part.sliced), level
        ),
        prompts.JURISDICTION_QUESTION,
        BurstJurisdictionAnswer,
        context=[
            now_block(now),
            *reduction.part.blocks,
            burst_events_block(messages, summaries),
            prompts.records_block(records),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        budget=prompts.burst_jurisdiction_budget(len(messages)),
        reduction=reduction,
    )
    return answer, Cost().plus(raw)


async def run_batch_jurisdiction(
    asks: Asks,
    *,
    now: datetime,
    messages: Sequence[Message],
    records: Sequence[ExtractRecord],
    surfaces: Surfaces,
    verbs: Mapping[str, Verb],
    categories: Mapping[str, Category],
    reduction: Reduction,
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.batch_jurisdiction`` ask over the chunk's records and the surface slice."""
    level = surfaces.resistance()
    answer, raw = await asks.json(
        prompts.BATCH_JURISDICTION,
        prompts.resisted(
            prompts.with_slice(prompts.BATCH_JURISDICTION_FRAMING, reduction.part.sliced), level
        ),
        prompts.JURISDICTION_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            *reduction.part.blocks,
            chunk_summary_block(messages),
            prompts.records_block(records),
            prompts.verbs_block(verbs.values()),
            prompts.categories_block(categories.values(), full=True),
        ],
        budget=prompts.BATCH_BUDGET,
        reduction=reduction,
    )
    return answer, Cost().plus(raw)


async def run_trim(
    asks: Asks,
    *,
    now: datetime,
    measured: int,
    aim: int,
    blocks: tuple[ContextBlock, ContextBlock],
    verbs: Mapping[str, Verb],
    part: tuple[int, int] | None = None,
    max_seconds: float | None = None,
) -> tuple[JurisdictionAnswer, Cost]:
    """One ``ingest.trim`` ask: both surfaces, the verbs, the size and its aim (#953, #1279).

    ``aim`` is the size the pass aims for (half its trigger, #1279), told beside ``measured``:
    every trim has one, so the framing's aim and the ``SIZE`` block always agree.
    ``max_seconds`` bounds ``TRIM_BUDGET`` to what is left of the pass (#1148 F1); without one
    the deployment's per-ask limit applies (#564).

    ``blocks`` are the surfaces as the caller rendered them, before it stamped the ask's labels
    (#1393). ``part`` is ``(part, of)`` when they are one slice of a larger surface: the ask is
    told so and gets a ``SLICE`` block; ``measured`` stays the whole surface's size.
    """
    external, internal = blocks
    answer, raw = await asks.json(
        prompts.TRIM,
        prompts.trim_framing(part is not None),
        prompts.TRIM_QUESTION,
        JurisdictionAnswer,
        context=[
            now_block(now),
            external,
            internal,
            prompts.verbs_block(verbs.values()),
            prompts.size_block(measured, aim),
            *(() if part is None else (prompts.slice_block(*part),)),
        ],
        budget=(
            prompts.TRIM_BUDGET
            if max_seconds is None
            else replace(prompts.TRIM_BUDGET, max_seconds=max_seconds)
        ),
    )
    return answer, Cost().plus(raw)
