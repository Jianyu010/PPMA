"""Core-owned reply context: a greeting needs no memory; factual turns get a bounded view.

This chooses information, never an engine. The original turn, labels and deadline stay intact;
selection cannot retire entries, change their contents or grant data clearance (ADR-0047).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ppma.core.asking import json_block, text_block
from ppma.core.ingestor import closeness
from ppma.core.ingestor.surfaces import Surfaces, Thresholds
from ppma.core.surface.entry import Entry, Tier
from ppma.core.surface.render import estimate_tokens, render_surface
from ppma.hyper_agent.ports.ask import ContextBlock

REPLY_SURFACE_TOKENS = 8_000
"""A reply's memory budget, independent of which engine answers. Required IDs may exceed it."""

_GREETING = re.compile(r"(?:你好|您好|嗨|hello|hi|hey)[\W_]*\Z", re.IGNORECASE)
_WIDE_QUERY = re.compile(
    r"所有|全部|整体|汇总|总览|总结|最近|今天|明天|本周|这周|上周|"
    r"\b(?:all|everything|overview|summary|summarize|recent|today|tomorrow|week)\b",
    re.IGNORECASE,
)

SLICE_FRAMING = (
    "SURFACE_SCOPE describes the memory view supplied for this reply. It may be a selected "
    "part, not the entire memory. Absence from this view does not prove PPMA has no such memory. "
    "Do not claim a complete inventory from a partial view; qualify an answer when the supplied "
    "evidence is insufficient. A greeting-only view needs a natural greeting, not invented facts."
)


@dataclass(frozen=True, slots=True)
class ReplyContext:
    blocks: tuple[ContextBlock, ...]
    shown: int
    total: int
    greeting: bool
    tokens: int

    @property
    def partial(self) -> bool:
        return self.shown < self.total or self.greeting


def build(external: Sequence[Entry], turn: str) -> ReplyContext:
    """Select complete entries; preserve explicit IDs and their one-hop context even if large.

    Never truncate a record to fit. A required large record can still exceed a local window and
    legitimately reach an API; a bare greeting cannot drag an unrelated surface along with it.
    """
    greeting = _GREETING.fullmatch(turn.strip()) is not None
    selected = list(external)
    if greeting:
        selected = []
    elif estimate_tokens(render_surface(external, {})) > REPLY_SURFACE_TOKENS:
        entries = {entry.entry_id: entry for entry in external}
        named = {word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*", turn) if word in entries}
        words = closeness.content_words((turn,))
        matched = any(
            len(
                words
                & closeness.content_words((entry.claim.text, *closeness.strings(entry.claim.data)))
            )
            >= 2
            for entry in external
        )
        if _WIDE_QUERY.search(turn) or (not named and not matched):
            # A lexical selector cannot establish temporal/comprehensive scope or relevance to
            # an unmatched turn. Preserve the full view and let technical admission use the API.
            rendered = render_surface(external, {})
            return ReplyContext(
                (text_block("SURFACE_EXTERNAL", rendered),),
                len(external),
                len(external),
                False,
                estimate_tokens(rendered),
            )
        required = named | {
            link.to for key in named for link in entries[key].links if link.to in entries
        }
        # Do not replace a relevant oversized document with unrelated short entries merely to
        # satisfy the reply budget. Keeping it whole lets the technical router choose the API.
        required |= {
            entry.entry_id
            for entry in external
            if estimate_tokens(render_surface([entry], {})) > REPLY_SURFACE_TOKENS
            and words
            & closeness.content_words((entry.claim.text, *closeness.strings(entry.claim.data)))
        }
        surfaces = Surfaces(entries, {}, Thresholds({}, 0.0))
        selected, _ = closeness.select(
            surfaces,
            (closeness.Query(words, frozenset(required)),),
            budget=REPLY_SURFACE_TOKENS,
            must=lambda entry: entry.entry_id in required,
            keep=lambda entry: entry.tier == Tier.PROFILE,
        )
        relevant = [
            entry
            for entry in selected
            if words
            & closeness.content_words((entry.claim.text, *closeness.strings(entry.claim.data)))
        ]
        required |= {link.to for entry in relevant for link in entry.links if link.to in entries}
        required |= {
            link.to for key in tuple(required) for link in entries[key].links if link.to in entries
        }
        shown = {entry.entry_id for entry in selected}
        # The budget must not hide an explicitly requested or needed related source record.
        selected.extend(entry for entry in external if entry.entry_id in required - shown)
    rendered = render_surface(selected, {})
    blocks = [text_block("SURFACE_EXTERNAL", rendered)]
    if greeting or len(selected) < len(external):
        blocks.append(
            json_block(
                "SURFACE_SCOPE",
                {
                    "selection": "greeting" if greeting else "relevance",
                    "shown_entries": len(selected),
                    "total_entries": len(external),
                    "complete": False,
                },
            )
        )
    return ReplyContext(
        tuple(blocks), len(selected), len(external), greeting, estimate_tokens(rendered)
    )
