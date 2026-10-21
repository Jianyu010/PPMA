"""The gate stage (spec §6.1, prompts doc §1): noise, or worth digesting into which categories.

Context: ``NOW``, a relevant slice of both surfaces (#950, ``gate_slice``), the ``EVENT`` (with its
attachments) and the categories' names and one-line descriptions. The Core never sends ``user.*``
events, outcomes or mission reports here (spec §14 rule 1): the facade decides ``skip_gate`` and
those go straight to extract.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.core.asking import Asks, Cost, json_block, now_block
from ppma.core.ingestor import gate_slice, prompts
from ppma.core.ingestor.answers import GateAnswer
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.surface.categories import Category
from ppma.hyper_agent.ports.ask import Attachment
from ppma_contracts.envelope import Message


@dataclass(frozen=True)
class Gated:
    """The gate's verdict with the categories it picked (known ones only)."""

    noise: bool
    reason: str
    categories: tuple[Category, ...]
    unknown: tuple[str, ...]
    """Category names the gate named that no plug-in registers (dropped, noted)."""
    fast: bool = False
    """Whether the gate says the user is waiting on this event right now (#405). Meaningless on a
    noise verdict, and only acted on when the ``fast_events`` setting is on."""


async def run_gate(
    asks: Asks,
    *,
    now: datetime,
    message: Message,
    attachments: Sequence[Attachment],
    surfaces: Surfaces,
    categories: Mapping[str, Category],
    filters: Sequence[Mapping[str, object]] = (),
) -> tuple[Gated, Cost]:
    """One ``ingest.gate`` ask; raises what the ask raises (the caller contains it).

    ``filters`` are the space's intake filter rows (ADR-0042): one small ``FILTERS`` block, and a
    line of framing about it, only when there are any.
    """
    external, internal = gate_slice.blocks(surfaces, message)
    context = [
        now_block(now),
        external,
        internal,
        prompts.event_block(message),
        prompts.categories_block(categories.values(), full=False),
    ]
    if filters:
        context.append(json_block("FILTERS", list(filters)))
    answer, raw = await asks.json(
        prompts.GATE,
        prompts.GATE_FRAMING + (prompts.GATE_FILTERS_NOTE if filters else ""),
        prompts.GATE_QUESTION,
        GateAnswer,
        context=context,
        attachments=attachments,
        budget=prompts.GATE_BUDGET,
    )
    picked: list[Category] = []
    unknown: list[str] = []
    for name in answer.categories:
        if name in categories:
            if categories[name] not in picked:
                picked.append(categories[name])
        elif name not in unknown:
            unknown.append(name)
    if answer.verdict == "digest" and not picked:
        picked = list(categories.values())  # nothing usable picked: offer every category
    gated = Gated(
        noise=answer.verdict == "noise",
        reason=answer.reason.strip() or ("noise" if answer.verdict == "noise" else "digest"),
        categories=tuple(picked),
        unknown=tuple(unknown),
        fast=answer.fast and answer.verdict != "noise",
    )
    return gated, Cost().plus(raw)
