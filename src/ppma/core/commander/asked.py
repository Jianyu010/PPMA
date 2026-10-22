"""What PPMA asked the user lately, and how each ask ended (#690).

A ``ui.ask``'s work record stays in state after it is settled, so the Commander can see, across
wakes, what it already asked: the ``ASKED`` block lists the asks of the last ``ASKED_WINDOW``
(at most ``ASKED_LIMIT``, newest first) with how each ended: ``answered``, ``dismissed``,
``expired`` or ``silent`` (no outcome by its deadline). The answer's content is not repeated
here: it reached the Ingestor as the user's own words, and its entries are on the surface.

An ask the user left unanswered (dismissed, expired or silent) is an answer too. A new ``ui.ask``
that repeats one of those is withheld as unmet by the Core (:func:`repeated`), so silence never
brings the same question back. A repeat asks nearly the same (``SAME_WORDS`` content words shared,
most of the shorter question's); on the same entry (``about``) a looser overlap is enough
(``ENTRY_WORDS``). Sharing an entry alone is not a repeat: a different question about a busy entry
may still be asked. Pure functions over work records; the facade writes the records.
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

OVERLAP = 0.6
"""The share of the shorter question's content words the other must have to repeat it."""

SAME_WORDS = 3
"""Content words two questions must share to repeat each other on any entry."""

ENTRY_WORDS = 2
"""Content words two questions on a shared ``about`` entry must share (with half of the shorter
question's) to repeat each other."""

_WORD = re.compile(r"[a-z0-9#]+")

_STOP_WORDS = (
    "about and are can could did does for from has have how into its may might not our please "
    "shall should that the their them then there this was what when where which who why will "
    "with would you your"
)
_STOP = frozenset(_STOP_WORDS.split())
"""Words that say nothing about what a question is about."""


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
    answered_at: datetime | None = None
    """When the user's answer came in; ``None`` when none did. Rule 17 reads it (#1046)."""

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
                answered_at=record.answered_at,
            )
        )
    return tuple(sorted(found, key=lambda ask: (ask.asked_at, ask.id), reverse=True))


def within(asks: Sequence[PastAsk], now: datetime) -> tuple[PastAsk, ...]:
    """Every ask of the last ``ASKED_WINDOW``, newest first: what the Core's own checks read, so
    a busy space never pushes an ask out of them (#1067 review F5)."""
    since = now - ASKED_WINDOW
    return tuple(ask for ask in asks if ask.asked_at >= since)


def recent(asks: Sequence[PastAsk], now: datetime) -> tuple[PastAsk, ...]:
    """The asks the ``ASKED`` block shows: :func:`within`, at most ``ASKED_LIMIT``."""
    return within(asks, now)[:ASKED_LIMIT]


def _words(text: str) -> frozenset[str]:
    """The content words of ``text``: longer than two characters, not a stop word."""
    return frozenset(
        word for word in _WORD.findall(text.lower()) if len(word) > 2 and word not in _STOP
    )


def similar(one: str, other: str, *, shared: int = SAME_WORDS, overlap: float = OVERLAP) -> bool:
    """True when two questions share at least ``shared`` content words and ``overlap`` of the
    shorter one's: a short question needs as many shared words as a long one."""
    a, b = _words(one), _words(other)
    common = len(a & b)
    if not a or not b or common < shared:
        return False
    return common / min(len(a), len(b)) >= overlap


def repeated(question: str, about: Iterable[str], asks: Sequence[PastAsk]) -> PastAsk | None:
    """The unanswered past ask a new ``ui.ask`` repeats, or ``None``.

    It repeats one when its question is :func:`similar`, or, when it serves an entry that ask
    served, when the two share ``ENTRY_WORDS`` content words and half of the shorter one's. An
    answered ask is not checked here: a follow-up on its answer is legitimate (#494); the
    framing tells the model not to ask an answered question again.
    """
    serves = set(about)
    for ask in asks:
        if not ask.unanswered:
            continue
        if similar(question, ask.question):
            return ask
        if serves & set(ask.about) and similar(
            question, ask.question, shared=ENTRY_WORDS, overlap=0.5
        ):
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
    "within",
]
