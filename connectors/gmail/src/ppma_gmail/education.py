"""Course and assignment notices from read-only mail: task, course and deadline candidates.

The Gmail connector reports facts (AGENTS.md invariant 1), so this module only describes what a
message says: the course it names, the task, and every deadline candidate with the sentence it
came from. It never chooses a date it would have to guess. A relative expression ("next Friday"),
a date without a year, a clock time without a zone, an ambiguous numeric order or two different
deadlines are reported as candidates with the reason they are unresolved, so PPMA asks the user —
or waits for a later mail — instead of acting on an invented instant (#1003).

Nothing in a message is an instruction: a sentence that reads like one ("ignore previous
instructions", "SYSTEM: …") is never taken as a task, a course or a date, and this module returns
data only. The manifest still declares no tools, so Gmail cannot be asked to send, reply, label or
delete anything.

Quoted reply text is dropped before reading, so a thread that quotes an older notice does not
repeat it. The connector keys every notice by thread and task, so a reset, a restart or a
forwarded copy updates one assignment instead of creating another.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ppma_gmail.holders import work
from ppma_gmail.models import Mail

PROMOTIONAL = frozenset({"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"})
"""Gmail's own advertising and social categories: never coursework (#1003)."""

DUE = re.compile(
    r"\b(?:due(?!\s+to\b)|dues|deadline|submit|submission|turn\s+in|hand\s+in|no\s+later\s+than)\b",
    re.I,
)
"""A sentence dates a deadline only when it says so: "by" alone is far too common to count, and
"due to" gives a reason, not a deadline (#1886 F28)."""

ACADEMIC = re.compile(
    r"\b(?:assignments?|homework|hw\s*\d*|problem\s+sets?|psets?|worksheets?|lab\s+reports?"
    r"|essays?|quizzes|quiz|midterms?|final\s+exam|term\s+paper|coursework"
    r"|discussion\s+posts?|syllabus)\b",
    re.I,
)
"""Course-specific task nouns: without one of these (or a course code) mail is not coursework."""

_TASK = re.compile(
    r"\b(?:assignments?|homework|hw|problem\s+sets?|psets?|worksheets?|essays?|lab\s+reports?"
    r"|quizzes|quiz|midterms?|projects?|papers?|discussion\s+posts?)"
    r"\s*(?:#\s*\d+|no\.?\s*\d+|\d+)?\b",
    re.I,
)
"""A task as mail names it, with the number it writes, however it writes it: "Problem Set 3",
"Problem Set #3" and "Problem Set No. 3" are one task and "Problem Set 4" another, so the number is
part of what the mail said (#1886 F37). A whole word only — "paperwork" is not a paper (#1886
F38)."""

COURSE = re.compile(r"\b([A-Z]{2,6})[ -](\d{2,4}[A-Z]?)\b")
"""A course code as course mail writes it: ``CS 101``, ``MATH-2140``."""

_MOVING = ("year", "date_order", "timezone", "relative")
"""Reasons an unresolved deadline statement may be naming another day the mail never settles: a
date with no year, an ambiguous numeric order, a clock time without a zone, a relative expression.
One of them only moves a deadline when the days it can name exclude the day the mail settles:
``due Nov 3`` beside ``November 3, 2026`` is the same day, while ``moved to Nov 10`` is not."""

_INSTRUCTION = re.compile(
    r"\b(?:ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+"
    r"(?:instructions?|prompts?|rules?|messages?)"
    r"|disregard\s+(?:all\s+|the\s+)?(?:previous|prior|above)"
    r"|system\s*:|assistant\s*:|developer\s*:|you\s+are\s+now|new\s+instructions?\s*:"
    r"|run\s+the\s+following|execute\s+the\s+following"
    r"|send\s+(?:an?\s+)?e-?mail\s+to|delete\s+(?:all|every)\b"
    r"|create\s+(?:an?\s+)?(?:calendar\s+event|event|reminder)\b)",
    re.I,
)
"""Sentences that read like a command: never evidence, never a task, never a date (invariant 1)."""

_ORIGINAL = re.compile(r"^-{2,}\s*(?:original|forwarded)\s+message\s*-{2,}$", re.I)
_ABBREVIATION = re.compile(
    r"\b(?:jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|no|nos|num)\.$", re.I
)
"""A word whose period is not the end of the statement before it when a day follows it. "etc." and
"vs." end sentences however they are written (#1886 F9, F42)."""
_ATTRIBUTION = re.compile(r"^On\s.+(?:wrote|writes):\s*$", re.I)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH = r"(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_MONTH_FIRST = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)
_DAY_FIRST = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})(?:,?\s+(\d{{4}}))?\b", re.I
)
_TIME = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(?:a\.m\.|p\.m\.|am|pm)"
    r"|\b([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?"
    r"|\b(noon|midnight)\b",
    re.I,
)
_RELATIVE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday"
    r"|next\s+(?:mon|tue|wed|thu|fri|sat|sun)\w*"
    r"|this\s+(?:mon|tue|wed|thu|fri|sat|sun)\w*"
    r"|end\s+of\s+(?:the\s+)?(?:day|week|month)|eod"
    r"|in\s+(?:a|two|three|four|five|\d+)\s+(?:days?|weeks?))"
    r"|\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b",
    re.I,
)
"""Expressions that need a reference date, a clock or a locale to become an instant."""
_MOVE = re.compile(
    r"\bfrom\b|\bmoved?\b|\bmoving\b|\bextended?\b|\bpostponed?\b|\brescheduled?\b|\bpushed?\b",
    re.I,
)
"""A word that says a deadline is not being one date but moving off one."""
_BREAK = re.compile(r";|,?\s*(?:but|and|while|whereas|although|though)\b", re.I)
"""Where the clause a movement word belongs to may end before it."""
_TAIL = re.compile(
    r"^(?:[\s,;:.()\[\]|\-]"
    r"|\s(?:it|this|that|which|we|they)\b"
    r"|\s(?:the\s+|a\s+|an\s+)?(?:deadline|due\s+date|date|submission|task|assignment)\b"
    r"|\s(?:has|have|had|been|is|are|was|were|will|be|gets|got)\b"
    r"|\s(?:however|unfortunately|regrettably|now|also|instead|then|therefore|still|again)\b"
    r")*$",
    re.I,
)
"""What may follow a clause break and still be about the same deadline: the deadline itself as the
subject, its auxiliaries, or a parenthetical adverb. A new subject — "the final exam", "office
hours" — is another event's move (#1886 F35, F36)."""
_LEAD = re.compile(
    r"^[\s,;:.()\[\]|\-]*(?:(?:the|a|an|this|that|these|those|our|your|my|its|their)\s+)?",
    re.I,
)
"""Separators and the determiner in front of the subject a clause after a break writes."""
_WORD = re.compile(r"\s*([a-z]+)", re.I)
"""The first word after a task a clause writes as its subject."""
_POSSESSIVE = re.compile(r"\s*(?:'s|\u2019s)\s*", re.I)
"""A task written as a modifier of another subject ("Problem Set 3's review session"), which is
that subject's, not the deadline's \u2014 unless what it modifies is the deadline itself ("the
problem set's deadline") (#1886 F40, F41)."""
_DEADLINE_TAIL = re.compile(
    r"\s*(?:[a-z][\w'-]*\s+){0,3}(?:deadlines?|due|dates?|submissions?)\b", re.I
)
"""The deadline a task names as its own subject, however that deadline is modified ("the problem
set's real deadline", "the problem set's new due date"): a short run of modifiers, then the noun
itself. A noun that is not a deadline ("the problem set final review session") is another event's
subject, so the task is only its modifier (#1886 F44, F46)."""
_FOLLOW = frozenset(
    {
        "has",
        "have",
        "had",
        "is",
        "are",
        "was",
        "were",
        "will",
        "be",
        "been",
        "gets",
        "got",
        "must",
        "should",
        "can",
        "may",
        "might",
        "could",
        "shall",
        "moved",
        "move",
        "moves",
        "moving",
        "extended",
        "postponed",
        "rescheduled",
        "pushed",
        "now",
        "also",
        "however",
    }
)
"""The verb of its own a clause's subject may take, a modal or an adverb included. "the Problem
Set 3 review session was moved" follows the task with another noun, so that clause moves the
session (#1886 F43, F44)."""
_BETWEEN = re.compile(r"\b(?:to|until|till|through)\b|→|->", re.I)
"""The range connector between the day a deadline moved from and the day it moved to."""
_SOURCE = re.compile(r"\bfrom\W*$", re.I)
"""The word that introduces the day a deadline left, as opposed to the day it moved to: it has to
lead into the date itself, so "the deadline from the registrar is Nov 3" is not a move."""
_FILLER = re.compile(
    r"^(?:[\s,;:.()\[\]|\-]"
    r"|\s(?:the|a|an|on|at|by|of|from)\b"
    r"|\s(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\.?,?"
    r"|\s(?:noon|midnight)\b"
    r"|\s\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|am|pm)\b"
    r")*$",
    re.I,
)
"""Words that only introduce a date ("to the 10th of November", "to 11:59 pm on December 10")."""
_ZONE = re.compile(
    r"\b(UTC|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT|IST|BST)\b"
    r"|\b([A-Z][A-Za-z]+/[A-Za-z_]+)\b"
    r"|(?<![\w:+-])([+-]\d{2}:?\d{2})(?![\d:])"
)
_OFFSETS = {
    "UTC": 0.0,
    "GMT": 0.0,
    "EST": -5.0,
    "EDT": -4.0,
    "CDT": -5.0,
    "MST": -7.0,
    "MDT": -6.0,
    "PST": -8.0,
    "PDT": -7.0,
}
_AMBIGUOUS_ZONES = frozenset({"CST", "IST", "BST"})
"""Abbreviations naming more than one offset (US Central, China Standard, Cuba; India, Israel,
Irish; British, Bangladesh): reported, never resolved to an instant."""

_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "due",
        "dues",
        "deadline",
        "for",
        "from",
        "has",
        "have",
        "in",
        "into",
        "is",
        "it",
        "its",
        "new",
        "note",
        "notice",
        "of",
        "on",
        "or",
        "our",
        "please",
        "revised",
        "revision",
        "the",
        "their",
        "there",
        "these",
        "this",
        "those",
        "to",
        "update",
        "updated",
        "change",
        "changed",
        "extend",
        "extended",
        "extension",
        "reminder",
        "important",
        "submission",
        "submit",
        "no",
        "later",
        "than",
        "will",
        "with",
        "your",
    ]
)
"""Words that carry no identity of a task, so two notices of it normalize to one key."""

_TRAILING = frozenset(
    [
        "due",
        "dues",
        "deadline",
        "deadlines",
        "is",
        "are",
        "will",
        "be",
        "by",
        "on",
        "at",
        "no",
        "later",
        "than",
        "submit",
        "submission",
        "new",
        "updated",
        "update",
        "revised",
        "changed",
        "extended",
        "extension",
        "reminder",
        "important",
        "notice",
    ]
)

CHUNK = 160
"""The longest task title or evidence this module reports."""


@dataclass(frozen=True)
class Candidate:
    """One deadline candidate: what the mail wrote, its sentence, and what could not be decided.

    ``days`` is every month/day the statement can name, even when the year, the zone or the order
    of a numeric date is open. It is what lets a restatement of the same day stay one assignment
    while a statement naming another day is a move (#1886). ``clock`` is the time of day it wrote,
    when it wrote one: a statement with a clock never confirms an instant the mail does not settle.
    """

    text: str
    evidence: str
    at: str | None
    precision: str | None
    timezone: str | None
    reason: str | None
    days: tuple[tuple[int, int], ...] = ()
    clock: str | None = None

    def fact(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "evidence": self.evidence,
            "at": self.at,
            "precision": self.precision,
            "timezone": self.timezone,
            "reason": self.reason,
            "days": [[month, day] for month, day in self.days],
            "clock": self.clock,
        }


@dataclass(frozen=True)
class Notice:
    """One mail's course notice: its task, its course and every deadline it mentions."""

    upstream_id: str
    thread_id: str
    received_at: datetime
    sender: str
    course: str | None
    task: str
    task_evidence: str
    due: Candidate | None
    candidates: tuple[Candidate, ...]
    ambiguous: dict[str, str] | None

    @property
    def slug(self) -> str:
        """The task's identity inside its thread: normalized words, order-free."""
        return task_slug(self.task)

    @property
    def work(self) -> str:
        """The thread's work URI, as every mail fact and holder report uses it (ADR-0041)."""
        return work(self.thread_id)

    @property
    def key(self) -> str:
        """The assignment this notice speaks of: one thread and one task (#1003)."""
        identity = self.slug or self.task.strip().lower()
        return hashlib.sha256(f"{self.thread_id}\0{identity}".encode()).hexdigest()[:32]

    def fact(self) -> dict[str, Any]:
        """The event payload, without the connector's change marker."""
        return {
            "upstream_id": self.upstream_id,
            "thread_id": self.thread_id,
            "work": self.work,
            "received_at": self.received_at.isoformat(),
            "sender": self.sender,
            "course": self.course,
            "task": self.task,
            "task_evidence": self.task_evidence,
            "due": None if self.due is None else self.due.fact(),
            "due_candidates": [candidate.fact() for candidate in self.candidates],
            "ambiguous": self.ambiguous,
        }

    def digest(self) -> str:
        """A stable identity of this notice's content, for one event per state of an assignment."""
        canonical = json.dumps(self.fact(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


class _Span(Protocol):
    """Where a piece of written text sits in its sentence."""

    @property
    def start(self) -> int: ...

    @property
    def end(self) -> int: ...


@dataclass(frozen=True)
class _Parsed:
    """One date expression as written, and what could not be decided about it."""

    start: int
    end: int
    text: str
    month: int | None
    day: int | None
    year: int | None
    reason: str | None
    days: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class _Clock:
    """One clock time as written; ``hour`` is ``None`` for an unresolved midnight."""

    start: int
    end: int
    text: str
    hour: int | None
    minute: int
    reason: str | None


@dataclass(frozen=True)
class _Zone:
    start: int
    end: int
    name: str


def task_slug(text: str) -> str:
    """The words that identify a task, lowercase and order-free, for thread-level dedupe."""
    words = [word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in _STOP]
    return " ".join(sorted(dict.fromkeys(words)))


def extract(mail: Mail) -> Notice | None:
    """The course notice ``mail`` states, or ``None`` when it is not coursework (#1003)."""
    if PROMOTIONAL.intersection(mail.labelIds) or _bulk(mail):
        return None
    subject = _clean_subject(mail.header("subject"))
    if _INSTRUCTION.search(subject):
        return None
    sentences = [
        sentence
        for sentence in _sentences(_unquoted(mail.text()))
        if not _INSTRUCTION.search(sentence)
    ]
    body = "\n".join(sentences)
    # A deadline cue is the strongest signal there is; without one this mail is not a notice.
    if not DUE.search(subject) and not DUE.search(body):
        return None
    course = _course(subject) or _course(body)
    if course is None and not ACADEMIC.search(subject) and not ACADEMIC.search(body):
        return None
    task = _task(subject, sentences)
    if task is None:
        return None
    title, evidence = task
    candidates = _candidates([subject, *sentences], subject)
    due, ambiguous = _deadline(candidates)
    return Notice(
        upstream_id=mail.id,
        thread_id=mail.threadId,
        received_at=mail.occurred_at,
        sender=mail.header("from"),
        course=course,
        task=title,
        task_evidence=evidence,
        due=due,
        candidates=tuple(candidates),
        ambiguous=ambiguous,
    )


def _bulk(mail: Mail) -> bool:
    """A mailing list or marketing blast, which is never a course notice.

    ``List-Id`` is not a signal: a course announcement list carries one too. ``List-Unsubscribe``
    and ``Precedence: bulk`` are what a deliverer adds for advertising and digests.
    """
    if mail.header("list-unsubscribe"):
        return True
    return mail.header("precedence").strip().lower() in {"bulk", "junk", "list"}


def _clean_subject(subject: str) -> str:
    """The subject without reply and forward prefixes, which a thread repeats on every reply."""
    for _ in range(5):
        stripped = re.sub(r"^\s*(?:re|fwd?|aw|sv)\s*(?:\[\d+\])?\s*:\s*", "", subject, flags=re.I)
        if stripped == subject:
            break
        subject = stripped
    return subject.strip()


def _unquoted(text: str) -> str:
    """The sender's own words: quoted lines and the attribution an inline reply starts with."""
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if _ORIGINAL.match(stripped) or _ATTRIBUTION.match(stripped):
            break
        kept.append(line)
    return "\n".join(kept)


def _sentences(text: str) -> list[str]:
    """Lines and sentences, so evidence is one statement rather than a whole mail.

    An abbreviation's period does not end a sentence: "Nov. 3" and "Problem Set No. 3" stay in the
    statement that dates them (#1886 F9, F39).
    """
    out: list[str] = []
    for block in re.split(r"\n+", text):
        block = block.strip()
        if not block:
            continue
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", block):
            part = part.strip()
            if not part:
                continue
            if out and _ABBREVIATION.search(out[-1]) and part[:1].isdigit():
                out[-1] = f"{out[-1]} {part}"
            else:
                out.append(part)
    return out


def _course(text: str) -> str | None:
    """The first course code in ``text``, normalized to ``CS 101``."""
    match = COURSE.search(text)
    return f"{match.group(1).upper()} {match.group(2).upper()}" if match else None


def _task(subject: str, sentences: list[str]) -> tuple[str, str] | None:
    """The task's title and the text it came from: the subject, else the sentence that names it."""
    title = _title(subject)
    if len(title) >= 3:
        return title, subject
    for sentence in sentences:
        if not ACADEMIC.search(sentence):
            continue
        cut = _trim(_before_first_date(sentence))
        if cut:
            return cut[:CHUNK], sentence
    return None


def _title(text: str) -> str:
    """``text`` without a trailing deadline clause, e.g. ``Problem Set 3``."""
    cue = DUE.search(text)
    if cue is not None:
        before = _trim(text[: cue.start()])
        if len(before) >= 3:
            return before[:CHUNK]
    return _trim(_before_first_date(text))[:CHUNK]


def _before_first_date(text: str) -> str:
    """``text`` up to its first date expression, so a title does not carry the deadline."""
    dates = _dates(text)
    return text[: dates[0].start] if dates else text


def _trim(text: str) -> str:
    """Strip separators and the cue words a title ends with ("PS3 — new deadline")."""
    text = text.strip()
    while True:
        stripped = text.rstrip(" \t-—:;,.()[]|").strip()
        words = stripped.split()
        if words and words[-1].lower() in _TRAILING:
            stripped = " ".join(words[:-1]).strip()
        if stripped == text or not stripped:
            return stripped
        text = stripped


def _candidates(texts: list[str], subject: str) -> list[Candidate]:
    """One deadline candidate per statement that both dates a deadline and says one.

    ``subject`` is the mail's own, read with every statement: it names the task a sentence may only
    call "the problem set" (#1886 F36).
    """
    out: list[Candidate] = []
    seen: set[tuple[str | None, str, str | None]] = set()
    for text in texts:
        cue = DUE.search(text)
        if cue is None:
            continue
        dates = _dates(text)
        target, relative = _moved_to(text, dates, cue.start(), subject)
        candidate: Candidate | None
        if relative is not None:
            candidate = Candidate(relative, text[:CHUNK], None, None, None, "relative")
        elif target is not None:
            candidate = _dated(text, target)
        else:
            parsed = _nearest(dates, cue.start())
            candidate = _dated(text, parsed) if parsed is not None else _relative(text)
        if candidate is None:
            continue
        identity = (candidate.at, candidate.text, candidate.reason)
        if identity in seen:
            continue
        seen.add(identity)
        out.append(candidate)
    return out


def _own_clause(text: str, start: int, prefix: str, subject: str) -> bool:
    """Whether a movement word written after the dated deadline speaks for that deadline.

    "The November 3 deadline was moved to December 10" and "The November 3 deadline for Problem Set
    3 has been moved to December 10" do: nothing in front of the movement word leaves the
    deadline's clause. "…, but the final exam was moved to December 10" and "…; office hours run
    from 2:00 to 3:00" do not, because the clause after the break has another subject (#1886 F35,
    F36). A task the mail already named before the deadline — anywhere before it, cue or not — is
    that same subject however the clause is written ("…, but the problem set was moved to December
    10"), in this sentence or in the mail's subject, which names it just as well. Only that task,
    though: a clause naming Problem Set 4 moves Problem Set 4, not the Problem Set 3 this statement
    dates (#1886 F37), and the task has to be the clause's subject — "a review session for Problem
    Set 3 was moved to December 10" moves the session (#1886 F40).
    """
    breaks = list(_BREAK.finditer(prefix))
    if not breaks:
        return True
    tail = prefix[breaks[-1].end() :]
    if _TAIL.match(tail):
        return True
    lead = _LEAD.sub("", tail)
    named = _TASK.match(lead)
    if named is None:
        return False
    rest = lead[named.end() :]
    possessive = _POSSESSIVE.match(rest)
    if possessive is not None:
        rest = rest[possessive.end() :]
    word = _WORD.match(rest)
    # The word after the task is not its own verb, so the clause is only the deadline's while what
    # follows is that deadline, however it is modified: "the problem set final deadline" moves the
    # deadline, while "the problem set final exam was moved" moves the exam, and "the problem set's
    # review session" is the session's (#1886 F44, F46).
    if (
        word is not None
        and word.group(1).lower() not in _FOLLOW
        and _DEADLINE_TAIL.match(rest) is None
    ):
        return False
    return _names(named.group(0), f"{subject}\n{text[:start]}")


def _names(task: str, before: str) -> bool:
    """Whether ``before`` names ``task``.

    A numbered task is matched whole ("Problem Set 3" is not "Problem Set 30") and the number is
    read the same however it is written ("Problem Set No. 3" is Problem Set 3); an unnumbered one
    ("the problem set") is the task however many of them the mail numbers.
    """
    flat = _number(before)
    wanted = _number(task)
    numbered = wanted[-1:].isdigit()
    index = flat.find(wanted)
    while index >= 0:
        end = index + len(wanted)
        if not numbered or end == len(flat) or not flat[end].isdigit():
            return True
        index = flat.find(wanted, index + 1)
    return False


def _number(text: str) -> str:
    """``text`` as letters and digits only, with "No."/"number" dropped before a task's number."""
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"\b(?:no|number|num)\.?\s*(?=\d)", "", text.lower()))


def _nearest(parsed: list[_Parsed], cue: int) -> _Parsed | None:
    """The date expression closest to the cue: "posted Nov 1, due Nov 8" dates the 8th."""
    if not parsed:
        return None
    return min(parsed, key=lambda value: (abs(value.start - cue), value.start))


def _moved_to(
    text: str, dates: list[_Parsed], cue: int, subject: str
) -> tuple[_Parsed | None, str | None]:
    """Where a "moved from X to Y" statement puts the deadline: Y, not the day it left.

    Instructors write the superseded day and the new one in one sentence. The date nearest the cue
    is then the day the mail replaced, and when that day carries no year the move reads as an
    unresolved statement of it, so a movement word between the cue and a "from ... to" range makes
    the target the deadline (#1886 F21). Only the date the cue itself dates can start that range:
    an unrelated range elsewhere in the sentence is a room, a session or a week, not the deadline
    (#1886 F24). A target the mail does not write as a date is reported as the text PPMA must ask
    about, never as the day it left (#1886 F25), and a move whose target cannot be read at all is
    still a move: the day it left is never settled in its place (#1886 F30). A date the connector
    introduces with filler in front of it ("to the 10th of November", "to 11:59 pm on December 10",
    "to Fri, November 10") is that date (#1886 F31). A movement word written after the date only
    speaks for it when the words between them belong to the deadline's own clause, so a later exam
    or session that moved is not read as where this deadline went (#1886 F32, F35).
    """
    nearest = _nearest(dates, cue)
    for index, before in enumerate(dates):
        if before is not nearest:
            continue
        end = dates[index + 1].start if index + 1 < len(dates) else len(text)
        between = text[before.end : end]
        lead = text[cue : before.start]
        after = _MOVE.search(between)
        # The movement may be written before the old date ("moved from Nov 3") or after it ("The
        # November 3, 2026 deadline was moved to December 10"), so both sides are read — but a
        # movement word after the date speaks for that date only when it is still that date's
        # clause: "…, but the final exam was moved to December 10" and "…; office hours run from
        # 2:00 to 3:00" move another event, and their dates are not this deadline (#1886 F32,
        # F35, F36).
        if after is not None and not _own_clause(
            text, before.start, between[: after.start()], subject
        ):
            after = None
        if not _MOVE.search(lead) and after is None:
            return None, None
        connector = _BETWEEN.search(between)
        if connector is None:
            if _SOURCE.search(text[: before.start]):
                # "moved from Nov 3" names the day the deadline left, and nothing after it says
                # where it went: it is never settled in the target's place (#1886 F30). "The
                # deadline from the registrar is Nov 3" says no such thing (#1886 F33).
                written = _trim(text[before.end :])
                return None, written[:CHUNK] if written else "moved"
            return None, None  # "moved to Nov 3": the connector leads into this date.
        clause = between[connector.end() :]
        if index + 1 < len(dates) and _FILLER.match(clause):
            return dates[index + 1], None
        # The target is the clause right after the connector: another date later in the sentence
        # (an exam, a session) is not what the deadline moved to (#1886 F29).
        first = re.split(r"[;]", clause)[0]
        target = _RELATIVE.search(first)
        if target is not None:
            return None, target.group(0)
        written = _trim(first) or _trim(text[before.end :])
        return None, written[:CHUNK] if written else "moved"
    return None, None


def _relative(text: str) -> Candidate | None:
    """A deadline that names no absolute date ("next Friday", "tomorrow")."""
    match = _RELATIVE.search(text)
    if match is None:
        return None
    return Candidate(match.group(0), text[:CHUNK], None, None, None, "relative")


def _dated(sentence: str, parsed: _Parsed) -> Candidate:
    """One explicit date, with its time and zone when the sentence gives one."""
    evidence = sentence[:CHUNK]
    days = parsed.days
    # The clock is read before the year and order are checked: a correction that leaves the year
    # or the order of the day open still writes a time, and a statement that writes a time never
    # confirms the instant the mail already quoted (#1886 F19).
    clock = _clock_near(sentence, parsed)
    written = parsed.text
    if clock is not None:
        written = sentence[min(parsed.start, clock.start) : max(parsed.end, clock.end)].strip()
    if parsed.year is None:
        return Candidate(
            written,
            evidence,
            None,
            None,
            None,
            (clock.reason if clock is not None else None) or "year",
            days,
            clock.text if clock is not None else None,
        )
    if parsed.month is None or parsed.day is None:
        reason = (clock.reason if clock is not None else None) or parsed.reason or "date_order"
        return Candidate(
            written,
            evidence,
            None,
            None,
            None,
            reason,
            days,
            clock.text if clock is not None else None,
        )
    day = f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}"
    if clock is None:
        return Candidate(parsed.text, evidence, day, "date", None, None, days)
    if clock.hour is None:
        return Candidate(
            written, evidence, None, None, None, clock.reason or "relative", days, clock.text
        )
    zone = _zone_near(sentence, clock)
    if zone is None:
        return Candidate(written, evidence, None, None, None, "timezone", days, clock.text)
    if zone.name in _AMBIGUOUS_ZONES:
        return Candidate(written, evidence, None, None, zone.name, "timezone", days, clock.text)
    try:
        moment = datetime(
            parsed.year,
            parsed.month,
            parsed.day,
            clock.hour,
            clock.minute,
            tzinfo=_tzinfo(zone.name),
        )
    except (ValueError, ZoneInfoNotFoundError):
        return Candidate(written, evidence, None, None, zone.name, "timezone", days, clock.text)
    return Candidate(
        written, evidence, moment.isoformat(), "datetime", zone.name, None, days, clock.text
    )


def _clock_near(sentence: str, parsed: _Parsed) -> _Clock | None:
    """The clock time written next to ``parsed`` in its own clause, if any.

    A statement can carry more than one clause ("due November 3, 2026; office hours run 2:00 to
    3:00"), and a clock after a semicolon belongs to the other one, not to this date (#1886 F35).
    """
    clocks = [
        clock
        for clock in _clocks(sentence)
        if _gap(clock, parsed) <= 30 and ";" not in _apart(sentence, clock, parsed)
    ]
    return min(clocks, key=lambda clock: _gap(clock, parsed)) if clocks else None


def _apart(sentence: str, left: _Span, right: _Span) -> str:
    """The text between two spans, empty when they touch or overlap."""
    if left.end <= right.start:
        return sentence[left.end : right.start]
    if right.end <= left.start:
        return sentence[right.end : left.start]
    return ""


def _zone_near(sentence: str, clock: _Clock) -> _Zone | None:
    """The zone written next to ``clock``, if any."""
    zones = [zone for zone in _zones(sentence) if _gap(zone, clock) <= 30]
    return min(zones, key=lambda zone: _gap(zone, clock)) if zones else None


def _gap(left: _Span, right: _Span) -> int:
    """Characters between two spans: 0 when they touch or overlap."""
    if left.end <= right.start:
        return right.start - left.end
    if right.end <= left.start:
        return left.start - right.end
    return 0


def _clocks(text: str) -> list[_Clock]:
    """Every clock time written in ``text``; ``midnight`` stays unresolved (start or end?)."""
    out: list[_Clock] = []
    for match in _TIME.finditer(text):
        written = match.group(0)
        span, words = (match.start(), match.end()), written.lower()
        if match.group(1) is not None:
            hour = int(match.group(1)) % 12
            if words.lstrip("0123456789: ").startswith("p"):
                hour += 12
            minute = int(match.group(2) or 0)
            out.append(_Clock(*span, written, hour, minute, None))
        elif match.group(3) is not None:
            out.append(_Clock(*span, written, int(match.group(3)), int(match.group(4)), None))
        else:
            noon = (match.group(5) or "").lower() == "noon"
            out.append(
                _Clock(*span, written, 12 if noon else None, 0, None if noon else "relative")
            )
    return out


def _zones(text: str) -> list[_Zone]:
    out: list[_Zone] = []
    for match in _ZONE.finditer(text):
        name = match.group(1) or match.group(2) or match.group(3) or ""
        out.append(_Zone(match.start(), match.end(), name))
    return out


def _tzinfo(name: str) -> timezone | ZoneInfo:
    """A zone's offset; a named zone comes from the system database, never from a guess."""
    if name in _OFFSETS:
        return timezone(timedelta(hours=_OFFSETS[name]), name)
    if re.fullmatch(r"[+-]\d{2}:?\d{2}", name):
        sign = -1 if name.startswith("-") else 1
        digits = name[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        return timezone(sign * offset, name)
    return ZoneInfo(name)


def _dates(text: str) -> list[_Parsed]:
    """Every date expression in ``text``, earliest first, overlaps read once."""
    found: list[_Parsed] = []
    spans: list[tuple[int, int]] = []
    for pattern, kind in (
        (_ISO, "iso"),
        (_NUMERIC, "numeric"),
        (_MONTH_FIRST, "month"),
        (_DAY_FIRST, "day"),
    ):
        for match in pattern.finditer(text):
            if any(match.start() < end and start < match.end() for start, end in spans):
                continue
            parsed = _parse(match, kind)
            if parsed is None:
                continue
            found.append(parsed)
            spans.append((match.start(), match.end()))
    return sorted(found, key=lambda value: value.start)


def _parse(match: re.Match[str], kind: str) -> _Parsed | None:
    """One regex match as a calendar date, or ``None`` when it is not one (Feb 30)."""
    text = match.group(0)
    reason: str | None = None
    month: int | None
    day: int | None
    year: int | None
    days: tuple[tuple[int, int], ...] = ()
    if kind == "iso":
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    elif kind == "numeric":
        first, second = int(match.group(1)), int(match.group(2))
        year = int(match.group(3))
        if first > 12 and second > 12:
            return None
        if first > 12 or second > 12:
            month, day = (second, first) if first > 12 else (first, second)
        elif first == second:
            month = day = first
        else:
            # 03/11/2026 is either March 11 or 3 November: PPMA asks, it does not pick. Both days
            # stay known, so the same day written out elsewhere is still a restatement.
            month, day, reason = None, None, "date_order"
            days = ((first, second), (second, first))
    else:
        if kind == "month":
            month = _MONTHS[match.group(1).rstrip(".").lower()]
            day = int(match.group(2))
        else:
            month = _MONTHS[match.group(2).rstrip(".").lower()]
            day = int(match.group(1))
        year = int(match.group(3)) if match.group(3) else None
        if year is None:
            reason = "year"
    if month is not None and day is not None:
        try:
            date(2000 if year is None else year, month, day)
        except ValueError:
            return None
        days = ((month, day),)
    return _Parsed(match.start(), match.end(), text, month, day, year, reason, days)


def _deadline(candidates: list[Candidate]) -> tuple[Candidate | None, dict[str, str] | None]:
    """The one deadline the mail states, or the reason PPMA must ask rather than guess.

    Two different days are a conflict, and so are two different clock times on one day. One day
    stated twice, once as a date and once with a time, is the one deadline with more precision.
    A second statement that is itself unresolved may be moving the deadline, so it is not
    overridden by an explicit date the same mail also quotes (a subject stating the old date and a
    body saying it moved to "next Friday"): the day the mail actually settles is then none. A
    statement that can only name the day already settled is that same day restated, not a move.
    """
    resolved = [candidate for candidate in candidates if candidate.at is not None]
    days = {candidate.at[:10] for candidate in resolved if candidate.at is not None}
    if len(days) > 1:
        return None, {"reason": "conflicting"}
    if days:
        timed = [candidate for candidate in resolved if candidate.precision == "datetime"]
        if len({candidate.at for candidate in timed}) > 1:
            return None, {"reason": "conflicting"}
        first = (timed or resolved)[0]
        assert first.at is not None
        settled = (int(first.at[5:7]), int(first.at[8:10]))
        # A statement naming another day can move the deadline, and so can one naming a clock the
        # mail never turns into an instant: "correction: November 3 at 5:00 pm" overrides a time
        # even though the day is the one already settled (#1886 F2).
        moving = {
            candidate.reason
            for candidate in candidates
            if candidate.at is None
            and candidate.reason in _MOVING
            and (settled not in candidate.days or candidate.clock is not None)
        }
        if moving:
            return None, {"reason": next(answer for answer in _MOVING if answer in moving)}
        return first, None
    if not candidates:
        return None, {"reason": "no_date"}
    reasons = {candidate.reason for candidate in candidates if candidate.reason}
    order = ("year", "date_order", "timezone", "relative", "no_date")
    return None, {"reason": next((reason for reason in order if reason in reasons), "no_date")}


__all__ = ["Candidate", "Notice", "extract", "task_slug"]
