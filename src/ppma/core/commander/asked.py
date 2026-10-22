"""What PPMA asked the user lately, how each ask ended (#690) and what it brought back (#1045).

A ``ui.ask``'s work record stays in state after it is settled, so the Commander can see, across
wakes, what it already asked: the ``ASKED`` block lists the asks of the last ``ASKED_WINDOW``
(at most ``ASKED_LIMIT``, newest first) with how each ended: ``answered``, ``dismissed``,
``expired`` or ``silent`` (no outcome by its deadline), and, when it ended ``answered``, the
user's answer — so a similar question can offer it as a quick choice (#1045).

An ask the user left unanswered (dismissed, expired or silent) is an answer too. A new ``ui.ask``
that repeats one of those is withheld as unmet by the Core (:func:`repeated`), so silence never
brings the same question back. A repeat asks nearly the same (``SAME_WORDS`` content words shared,
most of the shorter question's); on the same entry (``about``) a looser overlap is enough
(``ENTRY_WORDS``). Sharing an entry alone is not a repeat: a different question about a busy entry
may still be asked. Pure functions over work records; the facade writes the records.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
from typing import Any

from ppma.core.commander.work import WorkRecord
from ppma_contracts.standard import UI_ASK

ASKED_WINDOW = timedelta(days=14)
"""How far back the Commander sees its asks (and the Core checks a new ask against them)."""

ASKED_LIMIT = 10
"""The most past asks the ``ASKED`` block lists."""

ANSWER_HALF_LIFE = timedelta(days=30)
"""How fast a past answer's weight halves with age (#1045): one month old counts half."""

SUGGESTION_LIMIT = 3
"""The most quick-choice answers a question similar to past ones offers (#1045)."""

SUGGESTION_FLOOR = 0.001
"""The smallest summed score a past answer needs to become a quick choice (#1045): roughly ten
half-lives, so an answer from the last months still shows and one from years ago has decayed
away (ranked below recent ones long before that)."""

SUGGESTION_CHARS = 80
"""The longest past answer offered as a quick choice: a pasted paragraph is no button (#1066 F3)."""

ANSWER_CHARS = 200
"""The most characters of a past answer the ``ASKED`` block shows (#1066 F3)."""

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

_NEGATION = re.compile(r"\b(?:not|never|no|cannot|\w+n['\u2019]t)\b")
"""A word that turns a question around: two questions apart on it never share answers."""

_ITEM = re.compile(
    r"\"[^\"]*\"|“[^”]*”|\u2018[^\n\u2018]*\u2019(?!\w)|(?<!\w)'[^\n]*'(?!\w)"
    r"|`[^`]*`|\([^)]*\)|\[[^\]]*\]"
    r"|https?://\S+|\S*#\S+|\b\d+\b"
)
"""What names the item a question is about: a quoted, parenthesised or bracketed title, a link,
a ``#ref`` or a number (#1066 F8). A quote runs to the line's last closing quote that no letter
follows, so an apostrophe inside the title ("'Alex's guide'", "'students' rights'") does not end
it (#1066 F9, F10); two quoted titles in one question are set aside together."""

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
    answer: str | None = None
    """What the user answered, kept only when the ask ended ``answered`` (#1045)."""
    answered_at: datetime | None = None
    """When the user's answer came in; ``None`` when none did. Rule 17 reads it (#1046)."""
    option: int | None = None
    """Which offered option the user picked, when the answer was one (the inbox checks it is);
    ``None`` for free text. Only a picked option can account for an entry (#1119 F12)."""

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
            "answer": _clipped(self.answer),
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


def _clipped(answer: str | None) -> str | None:
    """``answer`` as ``ASKED`` shows it: one line, at most ``ANSWER_CHARS`` (#1066 F3)."""
    if answer is None:
        return None
    line = " ".join(answer.split())
    return line if len(line) <= ANSWER_CHARS else line[: ANSWER_CHARS - 1] + "…"


def _answer_text(record: WorkRecord) -> str | None:
    """The user's answer text on an answered ``ui.ask`` record: the outcome's result
    (``{"answer": …, "option_index": …}``), if it carries one."""
    answer = record.answer
    if not isinstance(answer, Mapping):
        return None
    result = answer.get("result")
    if not isinstance(result, Mapping):
        return None
    text = result.get("answer")
    if not isinstance(text, str) or not text.strip():
        return None
    return text.strip()


def _picked_option(record: WorkRecord) -> int | None:
    """The offered option the user picked on an answered ``ui.ask`` record: an ``option_index``
    that names one of the options the ask offered, with the answer text of that option (#1119
    F15). Any other index (no options offered, out of range, text that differs) is no pick."""
    answer = record.answer
    result = answer.get("result") if isinstance(answer, Mapping) else None
    index = result.get("option_index") if isinstance(result, Mapping) else None
    if not isinstance(index, int) or isinstance(index, bool):
        return None
    if not 0 <= index < len(record.options):
        return None
    text = _answer_text(record)
    return index if text == record.options[index].strip() else None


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
                answer=_answer_text(record) if how == "answered" else None,
                answered_at=record.answered_at,
                option=_picked_option(record) if how == "answered" else None,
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


def _overlap(one: str, other: str) -> float:
    """The share of the shorter question's content words the two share: :func:`similar`'s
    measure, as a grade (0 when they share nothing)."""
    a, b = _words(one), _words(other)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _shape(text: str) -> str:
    """``text`` without what names its item (:obj:`_ITEM`): the question's shape, so "who should
    I assign issue #1012 "…" to?" and the same about another issue read alike (#1045)."""
    return _ITEM.sub(" ", text)


def _fits(question: str, ask: PastAsk, serves: set[str]) -> bool:
    """Whether ``ask``'s answer may fit ``question``: :func:`repeated`'s similarity, or the same
    question shape about another item (:func:`_shape`); never across a negation (#1066 F2)."""
    if _negated(_shape(question)) != _negated(_shape(ask.question)):
        return False
    if similar(question, ask.question):
        return True
    if serves & set(ask.about) and similar(question, ask.question, shared=ENTRY_WORDS, overlap=0.5):
        return True
    return _same_shape(question, ask.question)


def _same_shape(one: str, other: str) -> bool:
    """Whether two questions ask the same about different items (#1045): every content word of
    the shorter shape is in the longer one (at least ``ENTRY_WORDS``), so "book the flight" and
    "cancel the flight" differ (#1066 F2)."""
    a, b = _words(_shape(one)), _words(_shape(other))
    return len(a & b) >= ENTRY_WORDS and (a <= b or b <= a)


_NOT_NEGATING = re.compile(r"\bwhether\s+or\s+not\b|\bor\s+not\b(?=\s*(?:[?.!,;]|$))")
"""Idioms with "not" that ask both ways, so they negate nothing (#1066 F11): "whether or not",
or an "or not" that ends a clause. "..., or not send it yet?" still negates (#1066 F12)."""


def _negated(question: str) -> bool:
    """Whether ``question`` asks the negative ("should I not …", "don't you …"). Read on the
    question's shape: a title "Notifications not delivered" negates nothing (#1066 F4)."""
    return _NEGATION.search(_NOT_NEGATING.sub(" ", question.lower())) is not None


_REASSURING = re.compile(r"\b(?:no\s+(?:problems?|worries|doubts?)|not\s+a\s+problem|why\s+not)\b")
"""Idioms with a negation word that go ahead rather than deny (#1119 F2). "Of course not" is a
denial and stays (#1119 F4)."""

_CLAUSE = re.compile(r"(?<!\d)[:.]|[:.](?!\d)|[,;!?\u2014\u2013]+|\s-\s|\bbut\b")
"""Where an answer's clauses split. Only a colon or period between two digits stays whole, so
"5:30" is one clause (#1119 F3) and "Move it to 5:30. Not 4:30." is two (#1119 F8)."""

_DENIAL = re.compile(
    r"\b(?:not|never|no|cannot|nope|nah|negative|nobody|nothing|none|neither|nor"
    r"|\w+n['\u2019]t|dont|didnt|doesnt|cant|wont|isnt|arent|wasnt|werent|hasnt|havent|hadnt"
    r"|shouldnt|wouldnt|couldnt|mustnt|neednt|aint)\b"
)
"""A denial's words: ``_NEGATION`` plus a contraction typed without its apostrophe ("dont",
"didnt") and the bare refusals ("Nope", "Nah", "Nobody sent it") (#1119 F6)."""

_CONTRAST = re.compile(r"^not\b")
"""A later clause that only rules out an alternative: "Move it to 5:30, not 4:30"."""


_TAKE_BACK = re.compile(
    r"(?:please\s+)?(?:cancel|stop|forget|abort|scrap|drop|leave)(?:\s+(?:it|that|this|everything))?"
    r"|(?:please\s+)?(?:hold\s+off|never\s+mind)|(?:i(?:'ve|\s+have)?\s+)?changed\s+my\s+mind"
)
"""A take-back without a negation word, when it is a whole clause: "Cancel that", "Forget it",
"Stop", "I changed my mind" (#1119 F16, F18). Matched only against a whole clause, so "leave it
at 5pm", "the bus stop" or "move or drop tennis" are no take-back (#1119 F19)."""


def refuses(answer: str) -> bool:
    """Whether ``answer`` refuses: a denial (:func:`denies`) or a clause that is a take-back
    (#1119 F16, F18, F19). Read on picked options and typed answers alike."""
    if denies(answer):
        return True
    clauses = (c.strip() for c in _CLAUSE.split(answer.lower()))
    return any(_TAKE_BACK.fullmatch(clause) for clause in clauses if clause)


def denies(answer: str) -> bool:
    """Whether ``answer`` refuses what it was asked about (#1119 F1-F5). Read to fail closed:
    any negated clause denies, so a refusal with a courtesy or a reason ("I can't, sorry", "I
    didn't send it, I was away") never reads as a go-ahead. Only two negations do not deny: a
    reassuring idiom ("No problem, book it") and a contrast after a clause that goes ahead
    ("Move tennis to 5:30, not 4:30"). A mixed answer ("I can't do 2pm, move it to 5:30") denies;
    PPMA then holds back rather than act on a refusal."""
    text = _REASSURING.sub(" ", answer.lower())
    clauses = [c.strip() for c in _CLAUSE.split(text) if c.strip()]
    return any(
        _DENIAL.search(clause)
        and not (index > 0 and _CONTRAST.match(clause) and not _DENIAL.search(clauses[0]))
        for index, clause in enumerate(clauses)
    )


def accounts_for(ask: PastAsk) -> bool:
    """Whether the user's answer to ``ask`` accounts for what it asked about (ADR-0032 Amendment
    2): it ended ``answered`` with an option the question offered (#1119 F12), and that option
    does not refuse it (:func:`refuses`). Free text never accounts: a question back ("Which
    meeting?") or a hedge ("Maybe") is no go-ahead, so rule 12 fails closed on it."""
    return (
        ask.ended == "answered"
        and ask.option is not None
        and bool(ask.answer)
        and not refuses(ask.answer or "")
    )


def accounted_entries(asks: Iterable[PastAsk]) -> frozenset[str]:
    """The entries the user's latest answer about each accounts for (#1119 F7). Answers are
    read in the order they came in, newest first (#1119 F9): the latest answered ask naming an
    entry decides it, so a later denial takes back what an earlier go-ahead placed. An answer
    that carries no text decides nothing (#1119 F10), nor does free text that does not refuse:
    it cannot place, so it does not take back either; a typed refusal does (#1119 F14)."""
    answered = [ask for ask in asks if ask.ended == "answered" and ask.answer]
    answered.sort(key=lambda ask: (ask.answered_at or ask.asked_at, ask.id), reverse=True)
    decided: dict[str, bool] = {}
    for ask in answered:
        if ask.option is None and not refuses(ask.answer or ""):
            continue  # free text that does not refuse decides nothing (#1119 F14, F16)
        verdict = accounts_for(ask)
        for entry_id in ask.about:
            decided.setdefault(entry_id, verdict)
    return frozenset(entry_id for entry_id, verdict in decided.items() if verdict)


def _offerable(answer: str) -> bool:
    """Whether ``answer`` makes a quick choice: one short line (#1066 F3)."""
    return "\n" not in answer and len(answer) <= SUGGESTION_CHARS


def _normalized(answer: str) -> str:
    """``answer`` as it groups: case and whitespace insensitive."""
    return " ".join(answer.casefold().split())


def suggested_answers(
    past: Sequence[PastAsk],
    question: str,
    about: Iterable[str],
    now: datetime,
    limit: int = SUGGESTION_LIMIT,
    allowed: Callable[[str], bool] = lambda _answer: True,
) -> tuple[str, ...]:
    """The user's past answers to questions similar to ``question``, best first (#1045).

    A similar answered ask is one :func:`repeated` would match (nearly the same question, or a
    looser overlap on an ``about`` entry the new question serves too), or one with the same
    question shape about another item (:func:`_shape`). Each scores its question :func:`_overlap`
    (on the whole question or its shape, the higher) times an exponential recency decay
    (:obj:`ANSWER_HALF_LIFE`), so an answer used often long ago loses to a rarer one from this
    year. Scores sum per answer — grouped
    case- and whitespace-insensitively, the latest original wording kept — and the best
    ``limit`` above :obj:`SUGGESTION_FLOOR` that ``allowed`` keeps come back (the filter before
    the cap, #1066 F7). One prior similar answer is enough.
    """
    serves = set(about)
    scores: dict[str, float] = {}
    wording: dict[str, str] = {}
    latest: dict[str, tuple[datetime, str]] = {}
    for ask in past:
        if not ask.answer or ask.unanswered or not _offerable(ask.answer):
            continue
        if not _fits(question, ask, serves):
            continue
        age = max((now - ask.asked_at).total_seconds(), 0.0)
        relevance = max(
            _overlap(question, ask.question), _overlap(_shape(question), _shape(ask.question))
        )
        score = relevance * 2.0 ** (-age / ANSWER_HALF_LIFE.total_seconds())
        key = _normalized(ask.answer)
        scores[key] = scores.get(key, 0.0) + score
        mark = (ask.asked_at, ask.id)
        if key not in wording or mark > latest[key]:
            wording[key] = ask.answer
            latest[key] = mark
    ranked = sorted(
        (key for key in scores if scores[key] > SUGGESTION_FLOOR),
        key=lambda key: (-scores[key], -latest[key][0].timestamp(), key),
    )
    kept = (wording[key] for key in ranked if allowed(wording[key]))
    return tuple(islice(kept, limit))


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
    "ANSWER_CHARS",
    "ANSWER_HALF_LIFE",
    "ASKED_LIMIT",
    "ASKED_WINDOW",
    "SUGGESTION_CHARS",
    "SUGGESTION_FLOOR",
    "SUGGESTION_LIMIT",
    "UNANSWERED",
    "PastAsk",
    "ended",
    "past_asks",
    "recent",
    "repeated",
    "similar",
    "suggested_answers",
    "within",
]
