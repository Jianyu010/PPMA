"""What PPMA asked the user lately, and how each ask ended (#690).

A ``ui.ask``'s work record stays in state after it is settled, so the Commander can see, across
wakes, what it already asked: the ``ASKED`` block lists the asks of the last ``ASKED_WINDOW``
(at most ``ASKED_LIMIT``, newest first) with how each ended: ``answered``, ``dismissed``,
``expired`` or ``silent`` (no outcome by its deadline). The answer's content is not repeated
here: it reached the Ingestor as the user's own words, and its entries are on the surface.

An ask the user left unanswered (dismissed, expired or silent) is an answer too. A new ``ui.ask``
that repeats one of those (it serves an entry the earlier ask served, or its question says nearly
the same) is withheld as unmet by the Core (:func:`repeated`), so silence never brings the same
question back. Pure functions over work records; the facade writes the records.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ppma.core.commander.work import WorkRecord
from ppma_contracts.standard import UI_ASK

ASKED_WINDOW = timedelta(days=14)
"""How far back the Commander sees its asks (and the Core checks a new ask against them)."""

ASKED_LIMIT = 10
"""The most past asks the ``ASKED`` block lists."""

UNANSWERED = ("dismissed", "expired", "silent")
"""How an ask ends when the user gave no answer: a new ask may not repeat it."""

SIMILAR = 0.5
"""Two questions repeat each other when their word sets overlap at least this much (Jaccard)."""

_WORD = re.compile(r"[a-z0-9#]+")


@dataclass(frozen=True, slots=True)
class PastAsk:
    """One finished ``ui.ask`` as the Commander sees it."""

    id: str
    target: str
    question: str
    about: tuple[str, ...]
    asked_at: datetime
    ended: str
    """``answered``, ``dismissed``, ``expired``, ``silent``, or the outcome's status."""

    @property
    def unanswered(self) -> bool:
        """True when the user gave no answer (dismissed, expired, silent)."""
        return self.ended in UNANSWERED

    def rendered(self) -> dict[str, Any]:
        """The ask as the ``ASKED`` block shows it."""
        return {
            "id": self.id,
            "target": self.target,
            "question": self.question,
            "about": list(self.about),
            "asked_at": self.asked_at.isoformat(),
            "ended": self.ended,
        }


def ended(record: WorkRecord) -> str | None:
    """How a ``ui.ask`` record ended; ``None`` while it is still open."""
    if record.status == "open":
        return None
    answer = record.answer
    if record.status == "silent" or answer is None:
        return "silent"
    status = answer.get("status") if isinstance(answer, dict) else None
    if status in ("executed", "modified", None):
        return "answered"
    return str(status)


def past_asks(records: Iterable[WorkRecord]) -> tuple[PastAsk, ...]:
    """The finished ``ui.ask`` records among ``records`` (settled ones included), newest first."""
    found: list[PastAsk] = []
    for record in records:
        if record.kind != "command" or record.type != UI_ASK:
            continue
        how = ended(record)
        if how is None:
            continue
        found.append(
            PastAsk(
                id=record.id,
                target=record.target or "",
                question=record.question or record.title,
                about=record.about,
                asked_at=record.issued_at,
                ended=how,
            )
        )
    return tuple(sorted(found, key=lambda ask: (ask.asked_at, ask.id), reverse=True))


def recent(asks: Sequence[PastAsk], now: datetime) -> tuple[PastAsk, ...]:
    """The asks of the last ``ASKED_WINDOW``, at most ``ASKED_LIMIT``, newest first."""
    since = now - ASKED_WINDOW
    return tuple(ask for ask in asks if ask.asked_at >= since)[:ASKED_LIMIT]


def _words(text: str) -> frozenset[str]:
    return frozenset(word for word in _WORD.findall(text.lower()) if len(word) > 2)


def similar(one: str, other: str) -> bool:
    """True when two questions say nearly the same (their word sets overlap ``SIMILAR``)."""
    a, b = _words(one), _words(other)
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= SIMILAR


def repeated(question: str, about: Iterable[str], asks: Sequence[PastAsk]) -> PastAsk | None:
    """The unanswered past ask a new ``ui.ask`` repeats, or ``None``.

    It repeats one when it serves an entry that ask served, or when its question is
    :func:`similar`. An answered ask is not checked here: a follow-up on its answer is
    legitimate (#494); the framing tells the model not to ask an answered question again.
    """
    serves = set(about)
    for ask in asks:
        if not ask.unanswered:
            continue
        if serves & set(ask.about) or similar(question, ask.question):
            return ask
    return None


__all__ = [
    "ASKED_LIMIT",
    "ASKED_WINDOW",
    "UNANSWERED",
    "PastAsk",
    "ended",
    "past_asks",
    "recent",
    "repeated",
    "similar",
]
