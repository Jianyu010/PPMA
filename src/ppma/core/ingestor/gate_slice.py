"""The gate's surface slice (#950): the entries closest to the event, under a token budget.

The gate only decides noise versus digest and which categories, yet it used to read both whole
surfaces. On a busy space that is most of its input tokens, and the cost grows with events times
surface size. This module holds the gate's budget; the ranking is ``closeness``'s, so the gate and
the stages that create entries pick their entries the same way (#1114).

The ranked entries are added while the rendered slice stays under ``GATE_SLICE_TOKENS``; a surface
small enough to fit is returned whole, so replay cassettes and small spaces see no change. The
same event and entries always give the same slice.
"""

from ppma.core.flow.labels import Labeller
from ppma.core.ingestor import closeness
from ppma.core.ingestor.prompts import surface_blocks
from ppma.core.ingestor.surfaces import SurfacePart, Surfaces
from ppma.core.surface.entry import Entry
from ppma.hyper_agent.ports.ask import ContextBlock
from ppma_contracts.envelope import Message

GATE_SLICE_TOKENS = 4000
"""How many estimated tokens of entries the gate's slice may carry, both blocks together.

Counted like the surface-size check (``surface.size.measure``/``render.estimate_tokens``:
``ceil(chars / 4)``), a small, named starting budget (#950). The gate reads just these entries
instead of both whole surfaces, so its input cost stops growing with the whole surface.
"""

content_words = closeness.content_words
"""Re-exported: the exit check's slice shares the gate's word rules (``commander.exit_slice``)."""


def select(surfaces: Surfaces, message: Message) -> tuple[list[Entry], list[Entry]]:
    """The entries closest to the event, under the budget, split ``(external, internal)``."""
    return closeness.select(surfaces, closeness.queries((message,)), budget=GATE_SLICE_TOKENS)


def blocks(surfaces: Surfaces, message: Message) -> tuple[ContextBlock, ContextBlock]:
    """``SURFACE_EXTERNAL`` and ``SURFACE_INTERNAL`` for the gate: the slice, same rendering."""
    external, internal = select(surfaces, message)
    return surface_blocks(external, internal, surfaces.open_work)


def part(surfaces: Surfaces, labeller: Labeller, message: Message) -> SurfacePart:
    """The gate's slice as a reducible part (#447), retried from the permitted entries (#950)."""
    return closeness.part(
        surfaces, labeller, closeness.queries((message,)), budget=GATE_SLICE_TOKENS
    )
