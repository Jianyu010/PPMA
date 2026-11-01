"""From the answered ``CommanderAnswer`` to a ``CommandProposal`` (plan §8, the per-item rules).

Each answered command goes through ``tools.check_command``: a valid one becomes a
``CommandDraft`` (``calibrated=False``: the facade calibrates), an invalid one an unmet
capability cited in the basis, and the others still issue (rule 9). The dispatch's budget
derives from its deadline (plan §12 deviation 8). A dispatch decided together with a query or
a ``ui.ask`` that will be issued is held as unmet: the mission would start before the answer it
may need (#252); the answer wakes the Commander, which dispatches with it in ``OPEN_WORK``. Plan
ops are validated step by step. A bare tool name (``suggest_meal`` to ``diet``) is read as the
target's own tool when it declares one (#1008). The rule 2 fallback adds a Core ``ui.notify`` in its
own words, never the review, to the app a ``user_request`` came from when neither a ``ui.*`` command
nor one of that app's tools targets it (#1008). The PPMA inbox in the owner's
space showed the request at once (#695) and answered it from what PPMA holds while it was taken in
(a converse turn, ADR-0040), so there the Core adds nothing. ``about`` ids that name no
entry of the space are dropped from the binding (nothing dangles); the kept ones are cited as
``memory`` basis refs.

A request from the request box was answered from memory in the feed (ADR-0040): on its wake the
facade passes that reply in ``WokeBy.answered``. When every waking event is such an answered
request (``answered_only``; kinds ``user_request`` and ``surface_change`` only), a decision whose
only issued moves are ``ui.notify`` or ``ui.deliver_brief`` to the inbox is not issued and is
recorded as unmet: it would answer the user twice, maybe differently (#810).

Rule 12 (#262): an entry marked ``unplaced`` responds to something PPMA has no record of, so
only the user may be told or asked about it. A non-``ui.*`` command, a dispatch or an effect plan
bound to one is withheld as unmet; on a wake about one, an effect that names no entry it serves
is withheld too; and on the wake of the commit that marked it, when no ``ui.*`` command names the
entry, the Core adds a ``ui.notify`` to the app the event came in (once; an unregistered app is
recorded as unmet, never replaced by another app). A command's ``premises`` must each name a
live, placed entry, a work record in view, an answered ask or a ``user.request`` among the events
that woke the decision (#1695: shown on its wake, the request is on record even when intake kept
a fact from it and no entry or work record holds it; its source already reaches the flow check
through ``event_sources``); one that does not is withheld with the premise named. A ``ui.*``
command may also name an unplaced entry as its premise: telling or asking the user about it is
the point (ADR-0032 amendment 1).

Rule 13 (ADR-0033): a command whose flow carries a label its target is not cleared for is
withheld as unmet, with the label, its source apps and the owner's answer named; an undecided
pair is recorded as pending for the owner. A pair the owner pinned to ``limited`` lets the
command go with the arguments the tool's ``input_schema`` marks as values removed — only ``time``
and ``title`` arguments stay — and the basis names what was taken out (ADR-0033 decision 9).
A command's flow is that of the entries it binds and
of the entries that woke the Commander, or of the whole external surface when it binds nothing.
A ``ui.*`` command to an app the waking event came in is not checked: the user is told where
they are (ADR-0033 amendment 1). Nor is a claim or release (a tool tagged ``holding``) whose args
are only the URI of work its target app reported (#791): it carries the app's own information
back to it. One with any other arg is checked as usual; the copied-content check applies to both.
A plan's effect steps are checked the same way at install; a dispatch carries its flow's sources
to the mission (the engine check is HyperAgent's).

Commands for the user in the owner's space (#738, ``tools.user_target``): every ``ui.ask`` there
is issued to the PPMA app's own ``inbox``, whatever app the model named, and so is any ``ui.*``
its target does not take (its ``ui_commands``); plan steps are routed the same way. The feed is
the one place that can take a question's answer (one answer per command), and the desktop app
shows it as a notification and in its question window. Before, asks to ``came_in`` apps that
cannot ask (``code``) came back rejected, unseen.

Rule 15 (ADR-0039): an effect bound to a ``commitment`` someone else holds is withheld as unmet
with the holder named (a ``holder_hold`` basis ref, no Core notice); work nobody holds, or work
handed to PPMA, is claimed first when the app has a claim tool, and the Core adds the claim, rule
15's ``ui.ask``, an internal claim's notice and the release of work PPMA's failed dispatch held
or a won claim this wake left unused (``commander.holding``). Claims, releases, ``ui.*`` and
queries are never checked.

Asks in a row (#494): a ``ui.ask`` decided on the answer to a ``ui.ask`` counts one more than the
longest such chain that woke the Commander. Past ``MAX_ASKS_IN_ROW`` it is withheld as unmet: an
answer that does not settle the question is not asked again without bound (each round costs an
extract, a jurisdiction and a decide); the question stays as the user left it until something
else wakes the Commander.

Asked before (#690): a ``ui.ask`` that repeats a recent ask the user left unanswered (dismissed,
expired or silent; ``asked.repeated``: it serves an entry that ask served, or asks nearly the
same) is withheld as unmet with the earlier ask named. Silence is an answer: it never brings the
same question back.

Suggested answers (#1045): a ``ui.ask`` the model sends with no ``options`` gains the user's past
answers to similar questions as quick choices (``asked.suggested_answers``: relevance times a
recency decay, at most three, one prior answer enough) and keeps ``allow_free_text`` true. The
strings are the user's own earlier words, so the Core invents no text; the fill comes before the
checks, so they pass the copied-content record and rule 13 like any text, and one an app is not
cleared for is left out. Options the model gave are left alone, in their order.

Asked but not actionable (#1046, rule 17): a ``ui.ask`` that repeats a recent ask the user
*answered* is withheld when the answer was followed, within the window, by a command or dispatch
that failed or was rejected on an entry that ask served, and no newer successful outcome of the
same tool served that entry (``commander.failures``): PPMA does not ask a question whose answer
it cannot act on. The decide framing judges this first, with ``RECENT_FAILURES`` as evidence;
this rule is the Core's backstop, recorded like any held-back ask.

Rule 18 (#1091): in a decision that issues an effect command (not a ``ui.*`` command, a query or
a hold change), a model-written ``ui.notify`` or ``ui.deliver_brief`` about the same work (the
same app, or the PPMA inbox naming a shared ``about`` entry or none) is withheld as unmet before it
is issued: the effect has not run yet, and a notice must not say it happened before its
``command.outcome`` says ``executed``. When an effect or claim on the same work is withheld
instead, the notice is withheld too and the Core says in plain words that it did not go ahead
(#1765). On the outcome wake, a command the user chose (its decision
woke on an answered ask: ``WorkRecord.answers_to``) that came back failed or rejected gets one Core
``ui.notify`` in plain words naming the user's own answer and the app, never the app's error text,
even when ``RECENT_FAILURES`` keeps the model from asking again: that rule is about asks, not
notices.

Rule 21 (#1113, ``core/flow/health.py``): a ``ui.notify``, ``ui.deliver_brief`` or ``ui.ask``
bound to an entry whose sources *declare* the ``health`` label is withheld as unmet when the
text the user reads names a condition or does not suggest a doctor. The framing says the same
(``commander/prompts.py``); this is the Core's backstop for a model that ignores it. An
unlabelled source fails closed to every sensitive label for a clearance (rule 13), but it is not
known health content, so it does not make every notice about it health copy. The Core's own
notices (``fixed_text``) are not checked: it composes them itself.
"""

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError

from ppma.core import filters as intake
from ppma.core.asking import Cost, Withheld
from ppma.core.commander import allowlist, asked, failures, mission_ops
from ppma.core.commander.answers import (
    CommandAnswer,
    CommanderAnswer,
    DispatchAnswer,
    PlanOpAnswer,
)
from ppma.core.commander.call import SpaceView, entry_key
from ppma.core.commander.filter_ops import FILTER_NOTICE_RATIONALE, USER_WAKE_KINDS, FilterOp
from ppma.core.commander.filter_ops import validate as validate_filters
from ppma.core.commander.holding import (
    CLAIM_CONFIDENCE,
    HoldChange,
    Rule15,
    Wanted,
    can_tell,
    no_release_notice,
    taken_notice,
    tell_target,
)
from ppma.core.commander.plan_ops import validate_op
from ppma.core.commander.plans import PlanOp
from ppma.core.commander.proposal import CommandProposal, HeldDispatch
from ppma.core.commander.tools import (
    awaits_answer,
    changes_item,
    check_command,
    holding_tool,
    is_query,
    qualified_type,
    user_target,
)
from ppma.core.commander.wakes import WokeBy
from ppma.core.commander.work import WorkRecord, answer_sources
from ppma.core.decisions import BasisRef, CommandDraft, DispatchRequest, Refusal
from ppma.core.flow import check as flow_check
from ppma.core.flow import health as health_copy
from ppma.core.flow.content import ContentIndex, work_parts
from ppma.core.flow.labels import Pair, entry_sources, flow_of
from ppma.core.flow.state import FlowState
from ppma.core.mission_control.watch import WatchSpec
from ppma.core.records import INBOX_APP
from ppma.core.retrieval.types import ReadCoverage
from ppma.core.surface.entry import Entry, EventSource, Handle, Unplaced
from ppma.core.surface.handles import can_change, handle_for, handles_of
from ppma.core.surface.holding import INTERNAL_PREFIX
from ppma.core.workers.bound import dispatch_work
from ppma.hyper_agent.ports.harness import Budget, ContextItem
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY, USER_REQUEST

logger = logging.getLogger(__name__)

USER_REQUEST_KIND = "user_request"
"""The wake kind of a ``user.request`` (rule 2)."""

RULE_2_RATIONALE = "core rule 2: a user request always gets a user-facing answer"
"""Rationale of the acknowledgement the Core adds for an unanswered user request."""

RULE_12_RATIONALE = "core rule 12: a response PPMA cannot place is told to the user"
UNPLACED_TITLE = "A reply PPMA can't connect"
UNPLACED_CLOSING = "PPMA won't act on it; if you did that yourself, tell PPMA."
"""Rule 12's notice in plain words: what it seems to answer, and that PPMA holds off (#1278)."""
"""Rationale of the notice the Core adds for an unplaced entry no ``ui.*`` command names."""

UI_PREFIX = "ui."

MAX_ASKS_IN_ROW = 3
"""The most ``ui.ask`` commands in a row, each decided on the previous one's answer (#494), at
the default proactivity; each level sets its own (``proactivity.Level.asks_in_row``, #820)."""

ACKNOWLEDGEMENT = "PPMA has noted your request and is looking into it."
"""The rule 2 notice's body when the decision moved something (a command, a mission or a plan)."""

NOT_ACTED = "PPMA could not act on your request with your apps yet."
"""The rule 2 notice's body when the decision moved nothing. Never the model's review: that is
PPMA's own record of why, written over the whole surface, not an answer for the user (#1008)."""

RULE_2_TITLE = "About your request"
"""The rule 2 notice's title."""

FAILED_EFFECT_TITLE = "That did not go through"
"""The Core notice's title when a command the user chose fails (#1091)."""

FAILED_EFFECT_RATIONALE = (
    "core rule: a command the user chose through an answer failed; the user is told once"
)
"""Rationale of the failure notice the Core adds for a failed user-chosen command (#1091)."""

WAITING_FOR_EFFECT = (
    "withheld: an effect command in this decision changes the same work; its outcome is not in "
    "yet, so a notice about it may not say the effect happened"
)
"""Why a model-written notice about an effect's own work is not sent with that effect (#1091)."""

WITHHELD_EFFECT_NOTE = (
    "withheld: an effect or claim in this decision on the same work was withheld, so the notice "
    "would tell the user about work PPMA is not doing; the Core says so in plain words instead"
)
"""Why a model-written notice about a withheld effect or claim's work is not sent (#1765)."""

WITHHELD_EFFECT_TITLE = "I did not go ahead"
"""The Core notice's title when the effect or claim a model notice was about is withheld."""

WITHHELD_EFFECT_RATIONALE = (
    "core rule 18: a command this decision wanted on the same work was withheld; the user is "
    "told it did not happen, not the model's notice"
)
"""Rationale of the Core notice that replaces a model notice about withheld work (#1765)."""

RULE_15_WITHHELD = "withheld by core rule 15"
"""How rule 15's reasons start (``Rule15.check``): someone else holds the work."""

NOTICE_TYPES = frozenset({UI_NOTIFY, UI_DELIVER_BRIEF})
"""Commands that tell the user something, never change an app's data."""
CONTROL_CLAIMS = {
    "extend": re.compile(r"\bextend(?:s|ed|ing)?\b", re.IGNORECASE),
    "continue": re.compile(r"\bcontinu(?:e|es|ed|ing)\b", re.IGNORECASE),
    "finish": re.compile(r"\bfinish(?:es|ed|ing)?\b", re.IGNORECASE),
    "pause": re.compile(r"\bpaus(?:e|es|ed|ing)\b", re.IGNORECASE),
    "resume": re.compile(r"\bresum(?:e|es|ed|ing)\b", re.IGNORECASE),
    "revoke": re.compile(
        r"\b(?:revok(?:e|es|ed|ing)|cancel(?:s|led|ed|ing)?|stop(?:s|ped|ping)?"
        r"|terminat(?:e|es|ed|ing))\b",
        re.IGNORECASE,
    ),
}
"""Words a model notice uses when it claims one of these controls already happened."""

CONTROL_CLAIM_CONTEXT = {
    "continue": re.compile(r"\bwatch(?:es|ing)?\b", re.IGNORECASE),
}
"""Extra words a generic claim needs: "continue" alone often describes unrelated work (#170 F15)."""

READ_ONLY_SELF = ("yourself", "myself", "on your own", "your self", "you do it")
"""Words that leave the change to the user: asking that is the allowed fallback (#1092)."""

READ_ONLY_REASON = (
    "withheld: {entry_id} is {fact}; add the new event to PPMA's calendar "
    "(`eventkit.add_block`) and ask the user to move or delete the original themselves"
)
"""Why a move/remove on a read-only item is dropped, and what to do instead (#1092)."""

READ_ONLY_ELSEWHERE_REASON = (
    "withheld: through {app}, {entry_id} is {fact}; change it through {others} instead, with "
    "that app's id from the entry's handles"
)
"""Why a change through a read-only app is dropped when another app's handle may make it
(ADR-0046 point 6)."""

READ_ONLY_ASK_REASON = (
    "withheld: {entry_id} is {fact}, so do not offer moving or deleting it; add the new event "
    "to PPMA's calendar (`eventkit.add_block`) and ask the user to move or delete the original "
    "themselves"
)
"""Why an ask that offers moving/deleting a read-only item is dropped (#1092)."""


def _strings(value: object) -> list[str]:
    """Every string in a command's arguments, however deep."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _mission_lines(items: Iterable[str]) -> tuple[str, ...]:
    """A dispatch's completion criteria or stop conditions as the Core carries them (#763):
    trimmed, empty lines dropped, duplicates removed, order kept."""
    return tuple(dict.fromkeys(text for item in items if (text := item.strip())))


def is_read_only(entry: Entry, app: str | None = None) -> bool:
    """Whether PPMA may not change the entry's item through ``app`` (#1092, ADR-0046 point 6):
    that app's handle says so, or, for an app with no handle, every handle does."""
    return not can_change(entry, app)


def writable_through(entry: Entry) -> list[Handle]:
    """The handles through which PPMA may change the item: what to use instead (ADR-0046)."""
    return [handle for handle in handles_of(entry) if handle.changeable is not False]


def read_only_fact(entry: Entry, app: str | None = None) -> str:
    """The plain fact a read-only entry carries: where it lives and what PPMA may do."""
    handle = handle_for(entry, app) if app is not None else None
    if handle is not None and handle.container is not None and handle.kind is not None:
        return f"in your {handle.container} {handle.kind}; PPMA can read it but not change it"
    data = entry.claim.data
    calendar = data.get("calendar")
    if isinstance(calendar, str) and calendar.strip():
        where = f"in your {calendar.strip()} calendar"
    else:
        listing = data.get("list")
        where = (
            f"in your {listing.strip()} list"
            if isinstance(listing, str) and listing.strip()
            else ""
        )
    ability = "PPMA can read it but not change it"
    return f"{where}; {ability}" if where else ability


def names_item(entry: Entry, item_id: str) -> bool:
    """Whether the entry names this item: its id or the work URI an app reports, in its data or
    in any app's handle (ADR-0046)."""
    folded = item_id.casefold()
    return any(
        isinstance(value, str) and value.strip().casefold() == folded
        for key, value in entry.claim.data.items()
        if key in ("id", "work")
    ) or any(handle.item_id.strip().casefold() == folded for handle in entry.handles)


_OFFER = re.compile(
    r"\b(?:mov(?:e|es|ing)|delet(?:e|es|ing)|remov(?:e|es|ing)|reschedul(?:e|es|ing)"
    r"|cancel(?:s|ing|ling)?)\b"
)
"""An action word as an offer ("move it", "moving it"), not a report of what happened
("cancelled", "moved"): whole words only, gerunds included (#1092 review F10, F12)."""


def _offers_change(text: str) -> bool:
    """Whether a line offers PPMA changing the item: an action word, no hand-over to the user."""
    folded = text.casefold()
    if not _OFFER.search(folded):
        return False
    return not any(allowed in folded for allowed in READ_ONLY_SELF)


def _ask_offers_change(answered: CommandAnswer) -> bool:
    """Whether a ``ui.ask`` offers PPMA moving/deleting a read-only item (#1092).

    Each option is judged on its own: one option handing the change to the user ("I'll move it
    myself") never excuses another that offers PPMA doing it. The question is judged too:
    "Move the tennis block to 3pm?" offers it even when the options are plain.
    """
    options = answered.args.get("options")
    lines = [str(answered.args.get("question", ""))]
    if isinstance(options, list):
        lines.extend(str(option) for option in options)
    return any(_offers_change(line) for line in lines)


def _mentions(entry: Entry, text: str) -> bool:
    """Whether ``text`` names the entry's item: a word of its claim, read without the read-only
    fact (its container clause included) and without the container's own name."""
    data = entry.claim.data
    container = {
        word
        for key in ("calendar", "list")
        if isinstance(data.get(key), str)
        for word in re.findall(r"[\w']+", str(data[key]).casefold())
    }
    claim = _READ_ONLY_FACT.sub("", entry.claim.text).casefold()
    words = {
        w
        for w in re.findall(r"[\w']+", claim)
        if len(w) >= 4 and w not in _FACT_WORDS and w not in container
    }
    return bool(words & set(re.findall(r"[\w']+", text.casefold())))


_READ_ONLY_FACT = re.compile(
    r"\s*(?:In your [^.;]+ (?:calendar|list); )?PPMA can read it but not change it\.?",
    re.IGNORECASE,
)
"""The sentence the ingestor appends to a read-only entry (``ingestor.changeability``)."""


_FACT_WORDS = frozenset({"your", "calendar", "list", "that", "this", "with", "from"})
"""Words of the read-only fact and filler that do not identify an item (#1092)."""

_CONSENT_WORD = re.compile(r"[\w'@.+-]+")
"""A word of an answer or of an entry's claim, an address or a work URI included (#111)."""

_CONSENT_CLAUSE = re.compile(r"[,;!?\n]|\.(?=\s|$)|\bbut\b", re.IGNORECASE)
"""Where one thing the answer says ends and another begins (#111).

A full stop ends a clause only when it ends a sentence: ``alex@example.com`` is one word, and
splitting it at the dot left neither half naming the person the user chose (#111 review F11)."""

_CONSENT_REFUSAL = frozenset(
    {
        "not",
        "never",
        "no",
        "none",
        "nobody",
        "nothing",
        "except",
        "without",
        "skip",
        "avoid",
        "cannot",
        "nor",
        "neither",
        "don't",
        "didn't",
        "doesn't",
        "won't",
        "wouldn't",
        "shouldn't",
        "couldn't",
        "can't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "haven't",
        "hasn't",
        "hadn't",
    }
)
"""A word that refuses what follows it (#111): "not Jordan" is no consent to write to him."""

_CONSENT_REFUSAL_PAIRS = frozenset(
    {("instead", "of"), ("rather", "than"), ("other", "than"), ("opposed", "to")}
)
"""Words that refuse what follows them as plainly as ``not`` does ("Alex instead of Jordan")."""

_CONSENT_REFUSAL_WINDOW = 3
"""How far before a name a refusal word still governs it ("didn't mean Jordan" has two)."""

_CONSENT_STOP = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "his",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "no",
        "of",
        "on",
        "or",
        "our",
        "she",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "up",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)
"""Words a claim may share with any answer without naming it (#111)."""

_IDENTITY_ARGS = frozenset(
    {
        "to",
        "from",
        "cc",
        "bcc",
        "recipient",
        "recipients",
        "email",
        "emails",
        "address",
        "addresses",
        "attendee",
        "attendees",
        "invitee",
        "invitees",
        "guest",
        "guests",
        "person",
        "people",
        "contact",
        "contacts",
        "user",
        "users",
        "user_id",
        "member",
        "members",
        "owner",
        "assignee",
        "assignees",
        "target",
        "phone",
        "handle",
        "handles",
    }
)
"""Argument names that say who or what an effect acts on (#111 review F3): a value there is an
identity, so it may name an entry by its claim as well as by its id or handle."""


def _claim_words(entry: Entry) -> frozenset[str]:
    """The words that name the entry's item: its ids and handles, and its claim's words (#111).

    Read without the read-only fact and without the container's own name, as ``_mentions`` does.
    Short names (``Sam``, ``Li``) are words too: a consent matcher may not need four letters.
    """
    data = entry.claim.data
    words = {
        str(data[key]).strip().casefold()
        for key in ("id", "work")
        if isinstance(data.get(key), str) and str(data[key]).strip()
    }
    words.update(handle.item_id.strip().casefold() for handle in entry.handles if handle.item_id)
    container = {
        word
        for key in ("calendar", "list")
        if isinstance(data.get(key), str)
        for word in _CONSENT_WORD.findall(str(data[key]).casefold())
    }
    claim = _READ_ONLY_FACT.sub("", entry.claim.text).casefold()
    words.update(
        word
        for word in _CONSENT_WORD.findall(claim)
        if len(word) > 1
        and word not in _FACT_WORDS
        and word not in _CONSENT_STOP
        and word not in container
    )
    return frozenset(word for word in words if word)


def _claim_names(entry: Entry) -> frozenset[str]:
    """The words that are the entry's name: its claimed name, or the claim's first word (#111).

    Only these may be named by a prefix ("Alex" for "Alexandra"), because a common word of a
    claim would otherwise name an unrelated entry (#111 review F7).
    """
    named = entry.claim.data.get("name")
    if isinstance(named, str) and named.strip():
        return frozenset(_CONSENT_WORD.findall(named.casefold()))
    first = entry.claim.text.split()[:1]
    return frozenset(word.casefold() for word in first)


def _answer_tokens(answer: str) -> list[tuple[str, str, bool]]:
    """The words the answer says, as ``(as written, folded, refused)``.

    Read one clause at a time, and a refusal governs only the words just after it: "Alex isn't
    busy, invite him" still names Alex, while "Alex, not Jordan" does not name Jordan and
    "I didn't mean Jordan" does not either (#111 review F1). The refused words are kept, not
    dropped, so a question the answer refuses can be read for what it leaves standing
    (#111 review F13).
    """
    said: list[tuple[str, str, bool]] = []
    for clause in _CONSENT_CLAUSE.split(answer):
        tokens = [
            (match.group(0), match.group(0).casefold()) for match in _CONSENT_WORD.finditer(clause)
        ]
        for index, (raw, folded) in enumerate(tokens):
            window = [word for _, word in tokens[max(0, index - _CONSENT_REFUSAL_WINDOW) : index]]
            refused = any(word in _CONSENT_REFUSAL for word in window) or (
                tuple(window[-2:]) in _CONSENT_REFUSAL_PAIRS
            )
            said.append((raw, folded, refused))
    return said


def _answer_words(answer: str) -> list[tuple[str, str]]:
    """The words the answer says, as ``(as written, folded)``, minus those a refusal governs."""
    return [(raw, folded) for raw, folded, refused in _answer_tokens(answer) if not refused]


def _refused_words(answer: str) -> list[tuple[str, str]]:
    """The words of the answer a refusal governs, as written and folded (#111 review F13)."""
    return [(raw, folded) for raw, folded, refused in _answer_tokens(answer) if refused]


def _names_token(raw: str, folded: str, words: frozenset[str], names: frozenset[str]) -> bool:
    """Whether one written word names an entry's claim: the word itself, or the start of its name.

    A word the text writes with a capital may be the start of a longer name — "Alex" for
    "Alexander Smith" — but only of a *name*, never of any word of a claim (#111 review F7),
    and the word itself still counts ("Sam" for a contact claimed "Sam").
    """
    if folded in words:
        return True
    return (
        raw[:1].isupper()
        and len(folded) >= 3
        and any(name.startswith(folded) for name in names if len(name) > len(folded))
    )


def _names_words(text: str, words: frozenset[str], names: frozenset[str]) -> bool:
    """Whether ``text`` says one of ``words``: the word itself, or the start of a name."""
    return any(_names_token(raw, folded, words, names) for raw, folded in _answer_words(text))


MISSION_DIFFICULTY_FACTORS: dict[str, int] = {"easy": 1, "medium": 1, "hard": 2}
"""How the Core's difficulty reading sizes a dispatch's wall clock (#2239).

The configured ``mission_seconds`` is the budget the default difficulty gets — a missing or
unreadable value is ``medium`` (#855) — so today's 600 s path is unchanged. ``hard`` work gets
twice it, because a mission that needs more than the base can never finish inside it. The Core
judges difficulty itself, so no engine can enlarge its own budget by claiming to be hard.
"""


def mission_budget_seconds(mission_seconds: int, difficulty: str) -> int:
    """The wall clock one dispatch of ``difficulty`` gets out of the configured budget."""
    return mission_seconds * MISSION_DIFFICULTY_FACTORS.get(difficulty, 1)


@dataclass(frozen=True, slots=True)
class Settings:
    """What assembly needs from the Commander: the clock's now, the ids, the budget rules."""

    now: datetime
    ids: Callable[[], str]
    default_deadline: timedelta
    mission_seconds: int
    ask_lifetime: timedelta = timedelta(hours=24)
    """The most a Commander-set ``ui.ask`` deadline may reach (#1043): the expiry policy's own
    lifetime for it, so a model may only shorten a question's life, never stretch it — the
    desktop window closes at the expiry it is given, reads or no reads."""
    fast: bool = False
    """An early wake (#405): only what its allowlist lets through is actually issued, so an
    effect the allowlist withholds does not hold back a notice about the same work (#1091)."""
    model_version: str | None = None
    """The engine version that answered this wake's decide ask (#156, ADR-0006), stamped on the
    drafts that answer came back as, so its self-rating is only used once that version has passed
    its recalibration check. A Core-composed command is not stamped: the Core set its confidence,
    not the engine (#1802 review F1)."""


@dataclass(frozen=True, slots=True)
class FlowVerdict:
    """Rule 13's answer for one command: why it is held, or the reduced form it goes out in.

    Neither is set when the flow is clear and the command goes out as written. ``refs`` is the
    ``flow_reduced`` record of a reduction; the caller stores it only when the command really
    goes out, so a later check that withholds it leaves no ref claiming values were removed.
    """

    reason: str | None = None
    limited: flow_check.Limited | None = None
    refs: tuple[BasisRef, ...] = ()


class _Assembly:
    def __init__(
        self,
        space_view: SpaceView,
        woke_by: WokeBy,
        settings: Settings,
        coverage: ReadCoverage | None = None,
    ) -> None:
        self._view = space_view
        self._woke_by = woke_by
        self._settings = settings
        self._coverage = coverage
        """What the ask put in front of the model, when it could say (handoff §6.1, #1767).

        ``None`` means the ask did not declare a read set - a whole or sliced surface, or a
        caller that passes none - and then nothing here withholds on coverage grounds: absence of
        a declaration is not evidence that the entry was read, so it is also not evidence that it
        was not, and inventing a refusal for it would break every path that reads the surface
        whole."""
        self.commands: list[CommandDraft] = []
        self.unmet: list[str] = []
        self.unmet_refs: list[BasisRef] = []
        self.answer_grants = answer_grants(
            woke_by.plain_refs, space_view.work, space_view.entries, space_view.asked
        )
        """The answers this decision acts on (#111): the answered asks that woke it and every
        dispatch in view that followed an answer. What each answer showed is what the effects of
        those missions (and of a plan installed while their work is open) may act on."""
        self.answer_refs: list[BasisRef] = []
        """The answers a dispatch follows, recorded in its decision's basis (#111)."""
        self.held_dispatch: HeldDispatch | None = None
        """The mission held for this decision's queries or asks (#252, #839)."""
        self.about: list[str] = []
        self.notes: list[str] = []
        self.accounted = asked.accounted_entries(space_view.asked)
        """Entries the user's latest answer about each accounts for (ADR-0032 point 1): an
        unplaced one among them no longer holds back an effect."""
        self.answered_asks = frozenset(
            ask.id
            for ask in space_view.asked
            if ask.ended == "answered"
            and ask.answer
            and not asked.refuses(ask.answer)
            and all(e in self.accounted or not self._marked(e) for e in ask.about)
        )
        """Asks the user answered without refusing, picked or typed: a premise naming one
        resolves (the user's word is on record; #1119 F17). One about a marked entry resolves
        only while that entry is accounted for, so a typed answer never lifts rule 12."""
        self.unplaced: dict[str, Unplaced] = {
            entry_id: entry.unplaced
            for entry_id, entry in space_view.entries.items()
            if entry.active and entry.unplaced is not None and entry_id not in self.accounted
        }
        self.woken_unplaced = tuple(ref for ref in woke_by.plain_refs if ref in self.unplaced)
        self.model_drafts: list[CommandDraft] = []
        """The drafts issued from the model's own commands (rule 18, the failure dedupe)."""
        self.told: set[str] = set()
        """Unplaced entries an issued ``ui.*`` command names in ``about`` or ``premises``."""
        self.told_for: set[str] = set()
        """Apps an issued ``ui.*`` was meant for but went to ``inbox`` instead (#738): rule 2
        counts the request's app as answered."""
        self.flow_pending: list[tuple[str, str, str]] = []
        self.woke_entries = self._entry_ids(
            (
                *woke_by.plain_refs,
                *woke_by.newly_unplaced,
                *answered_missions(space_view.work.values()),
            )
        )
        self.external_ids = tuple(entry.entry_id for entry in space_view.external)
        self.answers = (
            *answer_sources(space_view.work.values(), about=woke_by.plain_refs),
            *space_view.event_sources,
        )
        self.content = ContentIndex.build(space_view.external)
        self.content_dependencies: set[str] = set()
        self.rule15 = Rule15(
            space=space_view.space,
            entries=space_view.entries,
            manifests=space_view.manifests,
            take_open=space_view.take_open,
            now=settings.now,
        )
        self.holds: list[HoldChange] = []

    def _entry_ids(self, refs: Iterable[str]) -> tuple[str, ...]:
        """The entries ``refs`` name: an entry id itself, a work record its ``about``."""
        found: list[str] = []
        for ref in refs:
            if ref in self._view.entries:
                found.append(ref)
            elif ref in self._view.work:
                found.extend(self._view.work[ref].about)
        return tuple(dict.fromkeys(found))

    def flow(self, bound: Iterable[str]) -> frozenset[Pair]:
        """The flow of something bound to ``bound`` (entries or work), decided on this wake."""
        return frozenset(("ppma", label) for label in self._view.missions.labels) | flow_of(
            self._view.labeller,
            self._view.entries,
            bound=self._entry_ids(bound),
            woke=self.woke_entries,
            surface=self.external_ids,
            also=self.answers,
        )

    def _flow_note(
        self,
        target: str,
        type_: str,
        bound: Iterable[str],
        args: Mapping[str, Any],
        *,
        apply: bool = True,
        drop: Iterable[str] = (),
        also: Iterable[Pair] = (),
    ) -> FlowVerdict:
        """Rule 13: why ``target`` may not receive this flow, or how it may.

        A set of holds the owner pinned to ``limited`` (ADR-0033 decision 9) lets the command go
        in the reduced form ``flow_check.reduce`` builds — its value-carrying arguments removed.
        ``apply`` says whether the reduced form is what this call issues (a command now) or only
        what a later call will issue (a plan step, checked again when it fires), in which case
        no ``flow_reduced`` ref is recorded here. ``drop`` names arguments the reduction must not
        keep even when their schema hint would (a retained title that copies content); ``also``
        adds flow pairs no entry of ``bound`` carries — a plan's install-time sources, so its
        check reads what the fire will check.
        """
        flow = self.flow(bound) | frozenset(also)
        found = flow_check.holds(target, flow, self._view.flow)
        if not found:
            return FlowVerdict()
        limited = flow_check.reduce(found, target, type_, args, self._view.manifests, drop=drop)
        if limited is not None:
            return FlowVerdict(
                limited=limited,
                refs=flow_check.reduced_refs(found, limited.removed) if apply else (),
            )
        self.flow_pending.extend(flow_check.pending(found, type_))
        self.unmet_refs.extend(flow_check.hold_refs(found))
        return FlowVerdict(reason=flow_check.reason(found))

    def _content_copied(
        self, target: str, args: dict[str, object], rationale: str = ""
    ) -> tuple[str, ...]:
        """The visible entries this outgoing text copies, kept as a dependency of the decision.

        Recorded whether or not the declared binding already holds the command: the entries
        still shaped it, and later revocation reads the decision's ``relied_on``. The parts of
        work URIs ``target`` reported itself are its own information, not copied (#1764).
        """
        copied = self.content.copied_from(args, rationale, known=self._known_to(target))
        self.content_dependencies.update(copied)
        return copied

    def _known_to(self, target: str, about: Iterable[str] = ()) -> frozenset[str]:
        """The work URI parts ``target`` reported, and those of the work ``about`` names: an
        identifier of work, never a copied fact (#1764)."""
        apps = {target} | {
            entry.source_app
            for entry_id in about
            if (entry := self._view.entries.get(entry_id)) is not None
            and entry.hold is not None
            and entry.source_app is not None
        }
        return frozenset().union(*(work_parts(self._view.entries.values(), app) for app in apps))

    def _content_note(self, target: str, type_: str, copied: Iterable[str]) -> str | None:
        """A copied surface fact contributes provenance even when the model binds elsewhere."""
        found = flow_check.holds(
            target,
            self._view.labeller.pairs(entry_sources(self._view.entries, copied)),
            self._view.flow,
        )
        if not found:
            return None
        self.flow_pending.extend(flow_check.pending(found, type_))
        self.unmet_refs.extend(flow_check.hold_refs(found))
        self.unmet_refs.extend(
            BasisRef(
                "flow_content", entry_id, "copied surface content; declared binding supplemented"
            )
            for entry_id in copied
            if flow_check.holds(
                target,
                self._view.labeller.pairs(entry_sources(self._view.entries, (entry_id,))),
                self._view.flow,
            )
        )
        return flow_check.reason(found)

    def _sensitive_copied_args(self, target: str, args: Mapping[str, Any]) -> tuple[str, ...]:
        """The arguments whose text copies an entry behind a label the target may need a
        clearance for, whatever the owner's current answer: the ones a ``limited`` clearance
        must not send even when the schema hint keeps them (#446). Recorded on a plan step at
        install, because the source entry may have left the surface when the step fires."""
        found: list[str] = []
        known = self._known_to(target)
        for name in self.content.copied_args(args, known=known):
            copied = self.content.copied_from({name: args[name]}, known=known)
            pairs = self._view.labeller.pairs(entry_sources(self._view.entries, copied))
            if flow_check.holds(target, pairs, FlowState()):
                found.append(name)
        return tuple(found)

    def _health_note(self, answered: CommandAnswer) -> str | None:
        """Rule 21: why this user-facing text may not go out as health copy, or ``None``.

        The entry it is about decides whether the check runs: only a source that *declares*
        ``health`` (its manifest's emission, or the owner's label) makes the text health copy; an
        unlabelled source fails closed for a clearance, not for this check.
        """
        if answered.type not in health_copy.TEXT_FIELDS:
            return None
        # What a work record is about is what the text is about (#1113 review F4), as ``flow``
        # reads it: a step bound to a work record must not slip past the check. And a text that
        # copies a surface entry is about it even when the model binds nothing or binds
        # elsewhere (#1113 review F6): the same supplement rule 13's flow makes.
        named = self._entry_ids((*answered.about, *answered.premises))
        # The work a notice is about is named by its URI: the handle in it is no health fact.
        copied = self.content.copied_from(
            answered.args, known=self._known_to(answered.target, named)
        )
        if not health_copy.entries_declare_health(
            self._view.labeller, self._view.entries, (*named, *copied)
        ):
            return None
        problem = health_copy.problem(
            " ".join(health_copy.outgoing_text(answered.type, answered.args))
        )
        return None if problem is None else f"{health_copy.WITHHELD} {problem}"

    def bind(self, ids: Iterable[str]) -> tuple[str, ...]:
        """The ``about`` ids that name an entry of the space, recorded for the basis."""
        kept: list[str] = []
        for entry_id in ids:
            if entry_id in self._view.entries:
                if entry_id not in kept:
                    kept.append(entry_id)
                if entry_id not in self.about:
                    self.about.append(entry_id)
            elif entry_id not in self._view.waking_requests:
                self.notes.append(f"about {entry_id!r} names no entry; dropped")
        return tuple(kept)

    def miss(self, ref: str, reason: str) -> None:
        self.unmet.append(f"{ref}: {reason}")
        self.unmet_refs.append(BasisRef("unmet", ref, reason))

    def _marked(self, entry_id: str) -> bool:
        """Whether ``entry_id`` names an entry carrying the unplaced mark, accounted for or not."""
        entry = self._view.entries.get(entry_id)
        return entry is not None and entry.is_unplaced

    def _placed(self, entry_id: str) -> bool:
        entry = self._view.entries.get(entry_id)
        return (
            entry is not None
            and entry.active
            and (not entry.is_unplaced or entry_id in self.accounted)
        )

    def _unplaced_note(self, ids: Iterable[str]) -> str | None:
        """Rule 12's reason when ``ids`` name an unplaced entry, else ``None``."""
        named = [entry_id for entry_id in dict.fromkeys(ids) if entry_id in self.unplaced]
        if not named:
            return None
        what = "; ".join(
            f"{entry_id} presupposes {self.unplaced[entry_id].presupposes!r}" for entry_id in named
        )
        return (
            f"withheld by core rule 12: {what}, which PPMA has no record of; "
            "only the user may be told or asked"
        )

    def _effect_note(self, about: Sequence[str]) -> str | None:
        """Rule 12 for any effect (non-``ui.*`` command, dispatch, effect plan)."""
        note = self._unplaced_note(about)
        if note is not None:
            return note
        if self.woken_unplaced and not about:
            return (
                "withheld by core rule 12: on a wake about an unplaced response "
                f"({', '.join(self.woken_unplaced)}), an effect must name the entries it serves"
            )
        return self._unread_note(about)

    def _unread_note(self, ids: Iterable[str]) -> str | None:
        """Why an entry this decision relies on was only listed in the menu, or ``None`` (#1767).

        Handoff A10-A12: a menu line is a pointer, not the entry. An effect whose premises name an
        entry the ask only previewed would be acting on text the model never saw, so it is withheld
        with the entry named - not re-read, not inferred from the preview, and not turned into a
        second business ask. Only ids the ask *listed* are refused: an id the ask never mentioned is
        left to the existing premise, unplaced and clearance rules, whose reasons are more
        specific."""
        if self._coverage is None:
            return None
        unread = [
            entry_id
            for entry_id in dict.fromkeys(ids)
            if entry_id in self._coverage.menu_versions
            and not self._coverage.read_in_full(entry_id)
        ]
        if not unread:
            return None
        named = ", ".join(repr(entry_id) for entry_id in unread)
        return (
            f"withheld: {named} was listed in the surface menu but its text was not read; "
            "a preview is not the entry"
        )

    def _answer_note(
        self,
        args: Mapping[str, Any],
        about: Sequence[str],
        target: str | None = None,
        type_: str | None = None,
    ) -> str | None:
        """Rule 22 (#111): a mission's effect acts only on what the user's answer named.

        The effect is held to the answer of the mission it serves — the dispatch whose work woke
        this decision, else the answers whose scope the effect's ``about`` touches — never to
        every answer at once, or one mission's answer would authorize another's recipient
        (#111 review F10). When nothing attributes it, every answer on record is authority, and
        then only what *all* of them named is authorized, so an effect cannot escape the rule by
        leaving ``about`` empty or binding it off the mission (#111 review F6) and a coalesced
        wake cannot merge two missions' consents into one (#111 review F10).

        A value in the arguments that names a *different* entry of the space is what a widened
        plan looks like — a recipient the user never named — and holds the command. An identity
        argument (``to``, ``recipient``) is read by its claim as well, since a tool writing to
        someone often takes the name (#111 review F3); a value that exactly names one entry is
        read as that entry alone, so ``Alex`` does not reach an ``Alexandra`` (#111 review F12).
        A value no entry places is left alone, as rule 12 leaves an unplaced premise.
        """
        grants = self.answer_grants
        if not grants:
            return None
        serving = self._serving(grants, about)
        named = self._named(serving)
        for value in _strings(args):
            item = value.strip()
            if not item:
                continue
            for entry in self._view.entries.values():
                if entry.entry_id in named or not entry.active or not names_item(entry, item):
                    continue
                return self._answer_refusal(serving, entry, item, about)
        for item in self._identity_values(target, type_, args):
            exact = [
                entry
                for entry in self._view.entries.values()
                if entry.active and item.casefold() in _claim_words(entry)
            ]
            candidates = (
                [entry for entry in exact if entry.entry_id not in named]
                if exact
                else [
                    entry
                    for entry in self._view.entries.values()
                    if entry.active and entry.entry_id not in named
                ]
            )
            for entry in candidates:
                if not _names_words(item, _claim_words(entry), _claim_names(entry)):
                    continue
                return self._answer_refusal(serving, entry, item, about)
        return None

    def _serving(
        self, grants: Sequence["AnswerGrant"], about: Sequence[str]
    ) -> tuple["AnswerGrant", ...]:
        """The grants one effect answers to (#111 review F10, F6), never an empty tuple.

        The dispatch whose work woke this decision serves every effect of that wake, and its
        report's effects are its own work's. Otherwise the scope of each answer — what its ask
        was about and what the user named — says which answer an effect belongs to. When no
        answer matches, every answer on record is authority: an effect that names work no answer
        touched must not thereby escape the rule, and the only value such an effect can
        legitimately carry is one they all named (see :meth:`_named`).

        Two missions' reports may share one wake, and then the effect's ``about`` still says
        which of them it serves: the grants bound to it are read alone, so one mission's report
        arriving beside another's does not withhold the recipient its own answer named
        (#111 review F15). Only an effect bound to none of them is held to all of them.
        """
        woke = set(self._woke_by.plain_refs)
        served = set(about)
        by_work = tuple(grant for grant in grants if grant.work in woke)
        if by_work:
            bound = tuple(grant for grant in by_work if (grant.about | grant.entries) & served)
            return bound or by_work
        by_about = tuple(grant for grant in grants if (grant.about | grant.entries) & served)
        return by_about or tuple(grants)

    @staticmethod
    def _named(serving: Sequence["AnswerGrant"]) -> frozenset[str]:
        """What the answers serving one effect together authorize (#111 review F10).

        One effect is held to one answer. Where the wake serves more than one mission's answer —
        a coalesced wake, or an effect whose ``about`` touches none — only what every one of
        those answers named is authorized. A union there is exactly what a widened plan needs:
        one mission's answer would authorize another mission's recipient.
        """
        allowed = [grant.entries for grant in serving]
        if not allowed:
            return frozenset()
        return frozenset(allowed[0].intersection(*allowed[1:]))

    @staticmethod
    def _answer_refusal(
        grants: Sequence["AnswerGrant"], entry: Entry, item: str, about: Sequence[str] = ()
    ) -> str:
        """The unmet reason for one effect argument the user's answer never named (#111).

        The ask named is the one whose mission this effect serves — the grant the effect's
        ``about`` points at — so ``explain`` does not cite an unrelated mission's question
        (#111 review F8).
        """
        served = set(about)
        grant = next(
            (grant for grant in grants if grant.about.intersection(served)),
            grants[0],
        )
        ask = grant.asks[0]
        return (
            f"withheld by core rule 22: {item!r} is {entry.entry_id} "
            f"({entry.claim.text!r}), which the user's answer to ask {ask.id} "
            f"({ask.question!r}) never named"
        )

    def _identity_values(
        self, target: str | None, type_: str | None, args: Mapping[str, Any]
    ) -> list[str]:
        """The values of a tool's identity-like arguments (#111 review F3).

        The tool's schema says which arguments name who or what the effect acts on; without a
        schema, the argument's own name does. Only those values are matched against an entry's
        claim — a body that mentions someone is not an effect on them.
        """
        manifest = self._view.manifests.get(target) if target is not None else None
        tool = (
            next((tool for tool in manifest.tools if tool.name == type_), None)
            if manifest is not None
            else None
        )
        schema = tool.input_schema if tool is not None else None
        properties = schema.get("properties") if isinstance(schema, Mapping) else None
        keys = (
            [key for key in properties if key.casefold() in _IDENTITY_ARGS]
            if isinstance(properties, Mapping)
            else [key for key in args if key.casefold() in _IDENTITY_ARGS]
        )
        return [text.strip() for key in keys for text in _strings(args.get(key)) if text.strip()]

    def _premise_note(self, premises: Sequence[str], *, to_user: bool) -> str | None:
        """Why a command's declared premises do not hold, or ``None`` when they all resolve.

        For a ``ui.*`` command (``to_user``) an unplaced entry is a resolved premise: telling or
        asking the user about it is what rule 12 allows (ADR-0032 amendment 1). A ``user.request``
        that woke this decision is one too (#1695): the request is on record and in view. A menu
        line is likewise enough for a ``ui.*`` command and never for an effect (#1767 A10)."""
        if not to_user:
            unplaced = self._unplaced_note(premises)
            if unplaced is not None:
                return unplaced
        missing = [
            premise
            for premise in dict.fromkeys(premises)
            if not self._placed(premise)
            and premise not in self._view.work
            and premise not in self.answered_asks
            and premise not in self._view.waking_requests
            and not (to_user and premise in self.unplaced)
        ]
        if missing:
            return (
                f"withheld: premise {', '.join(repr(p) for p in missing)} names no live entry "
                "or PPMA work on record"
            )
        if to_user:
            # Telling or asking the user about an entry is not an effect on an app, and the user
            # is the authority on their own memory: a preview is enough to ask about, and asking
            # is how the model hears the rest without a second read (#1767 A10 covers effects).
            return None
        return self._unread_note(premises)

    def _read_only_entries(self, answered: CommandAnswer) -> list[tuple[str, Entry]]:
        """The read-only entries this command names: by ``about``/``premises``, by an item id in
        any string argument, and, for an ask bound to nothing, by what its text mentions."""
        found: list[tuple[str, Entry]] = []
        named = (*answered.about, *answered.premises)
        # An ask changes nothing itself: it may offer what any app's handle can do (#1333 F3).
        app = None if answered.type == UI_ASK else answered.target
        for entry_id in dict.fromkeys(named):
            entry = self._view.entries.get(entry_id)
            if entry is not None and entry.active and is_read_only(entry, app):
                found.append((entry_id, entry))
        values = [v.strip() for v in _strings(answered.args) if v.strip()]
        text = " ".join(values) if answered.type == UI_ASK else ""
        for entry_id, entry in sorted(self._view.entries.items()):
            if not entry.active or not is_read_only(entry, app):
                continue
            if any(entry_id == seen for seen, _ in found):
                continue
            if any(names_item(entry, value) for value in values) or (
                not named and text and _mentions(entry, text)
            ):
                found.append((entry_id, entry))
        return found

    def _read_only_note(self, answered: CommandAnswer) -> str | None:
        """Why a change to a read-only item is withheld, or ``None`` (#1092).

        Never move or delete what the app can only read: add the new event to PPMA's calendar
        and ask the user to change the original themselves. An ask may offer that fallback, but
        never PPMA moving or deleting the item.
        """
        found = self._read_only_entries(answered)
        if not found:
            return None
        if answered.type == UI_ASK:
            if not _ask_offers_change(answered):
                return None
            entry_id, entry = found[0]
            return READ_ONLY_ASK_REASON.format(
                entry_id=entry_id, fact=read_only_fact(entry, answered.target)
            )
        if not changes_item(answered.target, answered.type, self._view.manifests):
            return None
        entry_id, entry = found[0]
        fact = read_only_fact(entry, answered.target)
        others = [handle.app for handle in writable_through(entry)]
        if others:
            return READ_ONLY_ELSEWHERE_REASON.format(
                app=answered.target, entry_id=entry_id, fact=fact, others=", ".join(others)
            )
        return READ_ONLY_REASON.format(entry_id=entry_id, fact=fact)

    def command(
        self,
        answered: CommandAnswer,
        *,
        rationale: str | None = None,
        fixed_text: bool = False,
        core_notice: bool = False,
    ) -> bool:
        """Validate one command; ``True`` when it became a draft.

        ``fixed_text`` marks a Core command whose text the Core composed and cleared itself (the
        rule 2 acknowledgement, the rule 12 notice): rule 13 is not applied again.
        """
        meant_for = answered.target
        answered = self._for_user(answered)
        # Rule 21 reads the model's own words: the past answers ``_suggested`` fills in below are
        # the user's, and one of them must not withhold the question it is offered with.
        health_note = None if fixed_text else self._health_note(answered)
        if not fixed_text:
            # the Core's own asks (rule 15) carry their fixed options and skip the content
            # record, so past answers are no part of them (#1066 review F5)
            answered = self._suggested(answered)
        reason = check_command(
            answered.target,
            answered.type,
            answered.args,
            self._view.manifests,
            space=self._view.space,
        )
        ref = f"{answered.target}.{answered.type}"
        to_user = answered.type.startswith(UI_PREFIX)
        flow: FlowVerdict | None = None
        if reason is None:
            reason = self._premise_note(answered.premises, to_user=to_user)
        if reason is None and not to_user:
            reason = self._effect_note(answered.about)
        if reason is None and not to_user and self._is_effect(answered.target, answered.type):
            reason = self._answer_note(
                answered.args, answered.about, answered.target, answered.type
            )
        if reason is None:
            reason = self._read_only_note(answered)
        bound = self.rule15.bound((*answered.about, *answered.premises), (answered.args,))
        if reason is None:
            reason = self.rule15.repeat_claim(answered.target, answered.type, bound)
        if holding_tool(answered.target, answered.type, self._view.manifests) is None:
            # telling or asking about the work uses it too: only a claim or release does not
            self.rule15.used.update(bound)
        if reason is None and not self.rule15.exempt(answered.target, answered.type):
            reason = self.rule15.check(bound, confidence=answered.confidence)
        asks_in_row = self._asks_in_row() if answered.type == UI_ASK else 0
        if reason is None and asks_in_row > self._view.proactivity.asks_in_row:
            reason = (
                f"withheld: the user has answered {asks_in_row - 1} asks in a row on this "
                "question; do not ask again, decide with what the answers say or leave it open"
            )
        # A Core-composed ask (rule 15) is tracked per hold, once per hand-over: the question
        # repeat checks would match two pieces of work by its fixed wording (#1067 review F2).
        if reason is None and answered.type == UI_ASK and not fixed_text:
            reason = self._asked_before(answered) or self._cannot_act_on(answered)
        if reason is None and not fixed_text and not self._skips_rule_13(answered):
            flow = self._flow_note(
                answered.target,
                answered.type,
                (*answered.about, *answered.premises),
                answered.args,
            )
            reason = flow.reason
        if reason is None and not fixed_text and answered.target != INBOX_APP and flow is None:
            # ``_flow_note`` already read the mission labels (they are part of the command's
            # flow): this check is only for a command that skipped rule 13 entirely.
            mission_flow = frozenset(("ppma", label) for label in self._view.missions.labels)
            mission_holds = flow_check.holds(answered.target, mission_flow, self._view.flow)
            if mission_holds:
                reason = flow_check.reason(mission_holds)
                self.flow_pending.extend(flow_check.pending(mission_holds, answered.type))
                self.unmet_refs.extend(flow_check.hold_refs(mission_holds))
        # A ``limited`` clearance lets the command go with its values removed (ADR-0033
        # decision 9): what the user's apps receive is the reduced form, and the basis says what
        # was taken out. What that form carries is what the content check reads, below.
        issued_args = (
            dict(answered.args) if flow is None or flow.limited is None else dict(flow.limited.args)
        )
        # A claim or release of the target's own work sends back only what the app reported
        # (#791): its args copy nothing, while its rationale is still read (#1764).
        copied = (
            ()
            if fixed_text
            else self._content_copied(
                answered.target,
                {} if self._own_work_only(answered) else issued_args,
                rationale if rationale is not None else answered.reason,
            )
        )
        # Only the owner's inbox exempts the content check: the app the waking event came in
        # may already have its own event's data, never another app's (#448).
        if (
            reason is None
            and not fixed_text
            and not flow_check.to_owner(answered.target, answered.type, self._view.space)
        ):
            reason = self._content_note(answered.target, answered.type, copied)
        if reason is None and health_note is not None:
            reason = health_note
        if reason is not None:
            self.miss(ref, reason)
            return False
        if flow is not None:
            # The reduction is real only now that every check passed: a withheld command must
            # not claim in the basis that values left PPMA.
            self.unmet_refs.extend(flow.refs)
        if to_user:
            named = (*answered.about, *answered.premises)
            self.told.update(entry_id for entry_id in named if entry_id in self.unplaced)
            if meant_for != answered.target:
                self.told_for.add(meant_for)
        about = answered.about
        if answered.type == UI_ASK:
            # An ask naming an unplaced entry only as a premise is still about it, so the
            # user's answer can account for it, or take back an earlier one (ADR-0032
            # Amendment 2; #1119 F11, F13).
            about = [*about, *(p for p in answered.premises if self._marked(p))]
        bound_about = self.bind(about)
        self.commands.append(
            CommandDraft(
                target=answered.target,
                type=answered.type,
                args=issued_args,
                confidence=min(1.0, max(0.0, answered.confidence)),
                calibrated=False,
                rationale=rationale if rationale is not None else answered.reason,
                expires_at=self._capped(answered),
                about=bound_about,
                asks_in_row=asks_in_row,
                answers_to=self._answered_asks(bound_about, answered.premises),
                core_notice=core_notice,
                # Only a draft the model decided carries the engine version its confidence came
                # from. A Core-composed command (rule 2, 12 and 15 notices and asks) sets its own
                # confidence, so attributing it to the decide engine would count those judgements
                # toward that engine's raw self-rating (#1802 review F1).
                model_version=None if fixed_text else self._settings.model_version,
            )
        )
        index = len(self.commands) - 1
        for entry_id in self.rule15.claimed_by(answered.target, answered.type, bound):
            self.holds.append(HoldChange(entry_id, "claim", index))
            self.rule15.claiming.add(entry_id)
        for entry_id in self.rule15.released_by(answered.target, answered.type, bound):
            self.holds.append(HoldChange(entry_id, "release", index))
        return True

    def _is_effect(self, target: str, type_: str) -> bool:
        """Whether a command changes an app's data: not ``ui.*``, a query or a hold change."""
        manifests = self._view.manifests
        type_ = qualified_type(target, type_, manifests)
        if type_.startswith(UI_PREFIX):
            return False
        manifest = manifests.get(target)
        if manifest is None or manifest.tool(type_) is None:
            return False  # an unknown tool is withheld as unmet: it changes nothing
        return (
            not is_query(target, type_, manifests)
            and holding_tool(target, type_, manifests) is None
        )

    def _runs(self, target: str, type_: str, expires_at: datetime | None) -> bool:
        """Whether an effect command can actually go out with this decision (#1091).

        A command past its deadline is withheld at commit, and an early wake's allowlist may drop
        it: either changes nothing, so a notice about the work is still free to go out.
        """
        if not self._is_effect(target, type_):
            return False
        if expires_at is not None and expires_at <= self._settings.now:
            return False
        if self._settings.fast:
            qualified = qualified_type(target, type_, self._view.manifests)
            return allowlist.fast_withheld(target, qualified, self._view.manifests) is None
        return True

    def issue_commands(self, answers: Sequence[CommandAnswer]) -> None:
        """Issue the model's commands, holding a notice about work an effect changes (rule 18).

        The effect has not run when the decision is made, so a notice about the same work could
        say it happened (a cleared tennis match that eventkit then refused). Such a notice waits
        until the effects and claims are validated, and is held when an effect on the same work
        really went out; a held notice makes no rule 2 or rule 12 bookkeeping. The user hears
        about the effect from its outcome, and a failure gets the Core's own notice
        (:meth:`tell_failed`). When an effect or claim on the same work was withheld instead, the
        notice would announce work PPMA is not doing ("I'm taking it on", #1765): it is held
        too, and the Core says in plain words that it did not go ahead (:meth:`_tell_withheld`).
        A claim that went out leaves its notice alone: a claim changes no app's data.
        """
        possible = [
            index
            for index, a in enumerate(answers)
            if (self._is_effect(a.target, a.type) and self._runs(a.target, a.type, a.expires_at))
            or self._is_claim(a.target, a.type)
        ]
        later = [
            index
            for index, answered in enumerate(answers)
            if answered.type in NOTICE_TYPES
            and any(self._same_work(answered, answers[effect]) for effect in possible)
        ]
        withheld: dict[int, str] = {}
        for index, answered in enumerate(answers):
            if index in later:
                continue
            reason = self._issue_model(answered)
            if reason is not None and index in possible:
                withheld[index] = reason
        told: set[int] = set()
        for index in later:
            answered = answers[index]
            went_out = [
                draft
                for draft in self.commands
                if self._runs(draft.target, draft.type, draft.expires_at)
                and self._same_work(answered, draft)
            ]
            missed = [w for w in withheld if self._same_work(answered, answers[w])]
            if went_out:
                self.miss(f"{answered.target}.{answered.type}", WAITING_FOR_EFFECT)
            elif missed:
                self.miss(f"{answered.target}.{answered.type}", WITHHELD_EFFECT_NOTE)
                for w in missed:
                    if w not in told:
                        told.add(w)
                        self._tell_withheld(answered, answers[w], withheld[w])
            else:
                self._issue_model(answered)

    def _is_claim(self, target: str, type_: str) -> bool:
        """Whether a command is a claim or release (rule 15): no effect, but work announced."""
        if target not in self._view.manifests:
            return False
        qualified = qualified_type(target, type_, self._view.manifests)
        return holding_tool(target, qualified, self._view.manifests) is not None

    def _tell_withheld(self, notice: CommandAnswer, withheld: CommandAnswer, reason: str) -> None:
        """The Core's plain-words notice that PPMA did not do ``withheld`` (#1765).

        Sent where the model's notice was going, about the same entries, with fixed text: the
        app, the tool and the kind of check that stopped it, never the withheld command's content
        or the reason's labels. Rule 15 asks the user itself about a hold it can hand over, so a
        claim it withheld for that ask is not told twice.
        """
        # Rule 15 binds the hold through premises and the work URI in args too (#1783 F2).
        bound = self.rule15.bound((*withheld.about, *withheld.premises), (withheld.args,))
        if reason.startswith(RULE_15_WITHHELD) and any(
            entry_id in self.rule15.wanted for entry_id in bound
        ):
            return
        manifest = self._view.manifests.get(withheld.target)
        app = manifest.display_name if manifest is not None else withheld.target
        type_ = qualified_type(withheld.target, withheld.type, self._view.manifests)
        self.command(
            CommandAnswer(
                target=notice.target,
                type=UI_NOTIFY,
                args={
                    "title": WITHHELD_EFFECT_TITLE,
                    "body": withheld_body(reason, app, type_),
                    "severity": "info",
                },
                about=notice.about,
                confidence=1.0,
            ),
            rationale=WITHHELD_EFFECT_RATIONALE,
            fixed_text=True,
        )

    def _issue_model(self, answered: CommandAnswer) -> str | None:
        """Issue one of the model's commands and remember its draft: why it was withheld, or
        ``None`` when it went out."""
        before = len(self.commands)
        missed = len(self.unmet_refs)
        if self.command(answered):
            if len(self.commands) > before:
                self.model_drafts.append(self.commands[-1])
            return None
        notes = [ref.note for ref in self.unmet_refs[missed:] if ref.kind == "unmet" and ref.note]
        return notes[-1] if notes else "withheld"

    def _same_work(self, notice: CommandAnswer, effect: CommandAnswer | CommandDraft) -> bool:
        """Whether a notice and an effect concern the same work.

        The notice is read where it will be delivered: in the owner's space every ``ui.*`` goes
        to the PPMA inbox whatever app the model named (#738). The same app always concerns the
        same work (a shared entry, or either bound to no entry: the model left ``about`` out), and
        so does the inbox: a notice to it tells the same work when it names a shared entry or
        leaves ``about`` out (#1091). A notice to another app about the same entry is not held:
        telling that app its own information is not claiming the effect (the flow-policy tests).
        """
        target = user_target(notice.target, notice.type, self._view.manifests, self._view.space)
        about = [entry_id for entry_id in notice.about if entry_id in self._view.entries]
        effect_about = [entry_id for entry_id in effect.about if entry_id in self._view.entries]
        shared = set(about) & set(effect_about)
        unbound = not about or not effect_about
        if target == effect.target:
            return bool(shared) or unbound
        return target == INBOX_APP and (bool(shared) or unbound)

    def tell_failed(self) -> None:
        """A plain-words notice for a failed command the user chose through an answer (#1091).

        The command came back ``failed`` or ``rejected`` on the wake that showed its outcome,
        and its decision woke on an answered ask: the user picked this, so PPMA tells them once
        that it did not happen. ``RECENT_FAILURES`` is about asks, not notices: it never silences
        this one.
        """
        for outcome in self._view.outcomes:
            if outcome.id not in self._woke_by.plain_refs or outcome.ok:
                continue
            if outcome.kind != "command" or not self._failed_effect(outcome):
                continue
            ask = self._chosen_after_answer(outcome)
            if ask is None:
                continue
            if any(
                draft.type in NOTICE_TYPES and set(draft.about) & set(outcome.about)
                for draft in self.model_drafts
            ):
                continue  # the model already tells the user about this work (#1099 review F8)
            target = tell_target(self._view.space, ask.target)
            if not can_tell(self._view.space, ask.target, UI_NOTIFY, self._view.manifests):
                self.miss(UI_NOTIFY, f"{ask.target} cannot show the user the failed command")
                continue
            self.command(
                CommandAnswer(
                    target=target,
                    type=UI_NOTIFY,
                    args={
                        "title": FAILED_EFFECT_TITLE,
                        "body": _failed_body(ask.answer, self._app_name(outcome)),
                        "severity": "warning",
                    },
                    about=outcome.about,
                    confidence=1.0,
                ),
                rationale=FAILED_EFFECT_RATIONALE,
                fixed_text=True,
            )

    def _app_name(self, outcome: failures.PastOutcome) -> str:
        """The failing app as the user knows it: its display name, else what the work was for."""
        record = self._view.work.get(outcome.id)
        manifest = self._view.manifests.get(record.target) if record and record.target else None
        return manifest.display_name if manifest is not None else "The app"

    def _failed_effect(self, outcome: failures.PastOutcome) -> bool:
        """Whether ``outcome`` is a command that changes an app's data (not a notice or query)."""
        record = self._view.work.get(outcome.id)
        if record is None or record.target is None or record.type is None:
            return not outcome.tool.startswith(UI_PREFIX)
        return self._is_effect(record.target, record.type)

    def _chosen_after_answer(self, outcome: failures.PastOutcome) -> asked.PastAsk | None:
        """The answered ask a failed command was issued to follow, or ``None``.

        The decision that issued the command woke on that ask's answer (``WorkRecord.answers_to``,
        stamped when it was issued): the path ask -> answer -> command. A later command on the same
        work, issued on another trigger, is not the user's choice and is never told as one.
        """
        record = self._view.work.get(outcome.id)
        if record is None or not record.answers_to:
            return None
        for ask in asked.within(self._view.asked, self._settings.now):
            if ask.ended == "answered" and ask.id in record.answers_to:
                return ask
        return None

    def _capped(self, answered: CommandAnswer) -> datetime | None:
        """The answer's ``expires_at``, a ``ui.ask`` one capped at the default lifetime (#1043):
        the desktop question window closes at the expiry it is given, even while the feed cannot
        be read, so a Commander may only shorten a question's life, never stretch it."""
        if answered.expires_at is None or answered.type != UI_ASK:
            return answered.expires_at
        cap = self._settings.now + self._settings.ask_lifetime
        if answered.expires_at <= cap:
            return answered.expires_at
        self.notes.append(
            f"ui.ask expires_at {answered.expires_at.isoformat()} capped at {cap.isoformat()}"
        )
        return cap

    def _for_user(self, answered: CommandAnswer) -> CommandAnswer:
        """A bare tool name gets its app's namespace (#1008); a ``ui.*`` in the owner's space goes
        where the user can see and answer it (#738)."""
        type_ = qualified_type(answered.target, answered.type, self._view.manifests)
        if type_ != answered.type:
            self.notes.append(f"'{answered.type}' read as {type_}")
            answered = answered.model_copy(update={"type": type_})
        target = user_target(answered.target, answered.type, self._view.manifests, self._view.space)
        if target == answered.target:
            return answered
        logger.info("%s for %r issued to %r (#738)", answered.type, answered.target, target)
        return answered.model_copy(update={"target": target})

    def _steps_for_user(self, item: PlanOpAnswer) -> PlanOpAnswer:
        """The plan's effect steps named and routed like a command (``_for_user``)."""
        steps = []
        for step in item.steps:
            command = step.command
            if command is not None:
                type_ = qualified_type(command.target, command.type, self._view.manifests)
                target = user_target(command.target, type_, self._view.manifests, self._view.space)
                if (target, type_) != (command.target, command.type):
                    step = step.model_copy(
                        update={
                            "command": command.model_copy(update={"target": target, "type": type_})
                        }
                    )
            steps.append(step)
        return item.model_copy(update={"steps": steps})

    def _asked_before(self, answered: CommandAnswer) -> str | None:
        """Why a new ``ui.ask`` repeats one the user left unanswered, or ``None`` (#690)."""
        question = str(answered.args.get("question", ""))
        # every ask of the window, not the ASKED block's ten (#1067 review F6)
        window = asked.within(self._view.asked, self._settings.now)
        earlier = asked.repeated(question, answered.about, window)
        if earlier is None:
            return None
        return (
            f"withheld: it repeats ask {earlier.id} ({earlier.question!r}), which the user left "
            f"{earlier.ended} on {earlier.asked_at.date().isoformat()}; silence or a dismissal "
            "is an answer, do not ask it again"
        )

    def _suggested(self, answered: CommandAnswer) -> CommandAnswer:
        """``answered``; a ``ui.ask`` without ``options`` gains the user's past answers to similar
        questions as quick choices (#1045).

        Filled before the checks, so the final args go through ``check_command``, the
        copied-content record (provenance, ``relied_on``) and rule 13 like any other text (#1066
        review F1). A past answer that copies an entry the target is not cleared for is left out
        rather than withholding the ask. ``allow_free_text`` is kept true; options the model gave
        are left alone.
        """
        if answered.type != UI_ASK or answered.args.get("options"):
            return answered
        suggested = list(
            asked.suggested_answers(
                self._view.asked,
                str(answered.args.get("question", "")),
                answered.about,
                self._settings.now,
                allowed=lambda option: self._may_carry(answered.target, option),
            )
        )
        if not suggested:
            return answered
        args = {**answered.args, "options": suggested, "allow_free_text": True}
        return answered.model_copy(update={"args": args})

    def _may_carry(self, target: str, text: str) -> bool:
        """Whether ``text`` copies no entry ``target`` is not cleared for (rule 13). The parts of
        work URIs ``target`` reported are its own information, as in the args (#1764, #1782)."""
        if flow_check.to_owner(target, UI_ASK, self._view.space):
            return True
        copied = self.content.copied_from({"options": [text]}, known=self._known_to(target))
        pairs = self._view.labeller.pairs(entry_sources(self._view.entries, copied))
        return not copied or not flow_check.holds(target, pairs, self._view.flow)

    def _cannot_act_on(self, answered: CommandAnswer) -> str | None:
        """Why a new ``ui.ask``'s answer cannot be acted on, or ``None`` (rule 17, #1046).

        It repeats an ask the user answered (nearly the same question, or nearly the same on a
        shared entry), that ask's answer was followed by a command or dispatch that failed or
        was rejected on an entry it served, and nothing has changed since: no newer successful
        outcome of the same tool served that entry.
        """
        question = str(answered.args.get("question", ""))
        serves = set(answered.about)
        outcomes = failures.recent(self._view.outcomes, self._settings.now)
        for ask in asked.within(self._view.asked, self._settings.now):
            if ask.ended != "answered":
                continue
            same_on_entry = bool(serves & set(ask.about)) and asked.similar(
                question, ask.question, shared=asked.ENTRY_WORDS, overlap=0.5
            )
            if not (same_on_entry or asked.similar(question, ask.question)):
                continue
            answered_at = ask.answered_at or ask.asked_at
            # telling or asking the user is not acting on an answer (#1067 review F4)
            acts = (o for o in outcomes if not o.ok and not o.tool.startswith(UI_PREFIX))
            for failure in acts:
                if not set(failure.about) & set(ask.about) or failure.at <= answered_at:
                    continue
                if failures.overcome(failure, outcomes):
                    continue
                return (
                    f"withheld: it repeats ask {ask.id} ({ask.question!r}), whose answer PPMA "
                    f"could not act on: {failure.what} ended {failure.outcome} on "
                    f"{failure.at.date().isoformat()}; do not ask again until PPMA can act on "
                    "the answer"
                )
        return None

    def _answered_asks(self, about: Sequence[str], premises: Sequence[str]) -> tuple[str, ...]:
        """The answered ``ui.ask`` work ids this command follows (#1091).

        Of the answered asks that woke this decision, those the command names in ``premises`` or
        whose entries it serves; when it names none of them, the one answered ask there is (never
        a guess among several): the decision woke on that answer and the command is its follow-up.
        """
        woke = [
            record
            for ref in self._woke_by.plain_refs
            if (record := self._view.work.get(ref)) is not None
            and record.kind == "command"
            and record.type == UI_ASK
            and record.status == "answered"
        ]
        named = [r for r in woke if r.id in premises or set(r.about) & set(about)]
        if not named and len(woke) == 1:
            named = woke
        return tuple(record.id for record in named)

    def _asks_in_row(self) -> int:
        """A new ``ui.ask``'s place in its chain: one more than the longest chain of an answered
        ``ui.ask`` that woke us, else 1 (a record from before #494 counts as 1)."""
        chains = [
            max(record.asks_in_row, 1)
            for ref in self._woke_by.plain_refs
            if (record := self._view.work.get(ref)) is not None
            and record.kind == "command"
            and record.type == UI_ASK
            and record.status == "answered"
        ]
        return 1 + max(chains, default=0)

    def _skips_rule_13(self, answered: CommandAnswer) -> bool:
        """A ``ui.*`` command to an app the waking event came in (the user is told where they
        are; ADR-0033 Amendment 1, #428), to the PPMA app's inbox (Amendment 2, #609), or a claim
        or release of the target's own work (#791)."""
        if flow_check.to_owner(answered.target, answered.type, self._view.space):
            return True
        if self._own_work_only(answered):
            return True
        return answered.type.startswith(UI_PREFIX) and answered.target in self._woke_by.event_apps

    def _own_work_only(self, answered: CommandAnswer) -> bool:
        """A claim or release whose every arg is the URI of work its target app reported: the
        app's own information going back to it (#791). Any other arg, and it is checked.

        ``about`` and ``premises`` are not looked at: like the wake, they shape the decision but
        never reach the app, which receives only the args and the rationale (``commit``), and the
        rationale stays under the copied-content check."""
        if holding_tool(answered.target, answered.type, self._view.manifests) is None:
            return False
        own = {
            entry.hold.work
            for entry in self._view.entries.values()
            if entry.active and entry.hold is not None and entry.source_app == answered.target
        }
        values = list(answered.args.values())
        return bool(values) and all(isinstance(v, str) and v in own for v in values)

    def dispatch(self, answered: DispatchAnswer | None) -> DispatchRequest | None:
        if answered is None:
            return None
        # Copied content is a dependency of the decision whether or not the dispatch is held:
        # the entries still shaped it, and later revocation reads its relied_on. Missions carry
        # copied content under its true flow; HyperAgent checks the engine. The completion
        # criteria and stop conditions are the same Commander-written surface text as the goal
        # and the context, so they are scanned and bound with them before the dispatch exists
        # (#763 F1): otherwise their labels and provenance would be dropped.
        completion = _mission_lines(answered.completion_criteria)
        stops = _mission_lines(answered.stop_conditions)
        mission_text = {
            "goal": answered.goal,
            "context": answered.context,
            "completion_criteria": " ".join(completion),
            "stop_conditions": " ".join(stops),
        }
        if answered.watch is not None:
            mission_text["watch"] = str(answered.watch)
        copied = self.content.copied_from(mission_text)
        self.content_dependencies.update(copied)
        holds = self.rule15.bound(answered.about, tuple(mission_text.values()))
        self.rule15.used.update(holds)
        now = self._settings.now
        deadline = answered.deadline or now + self._settings.default_deadline
        seconds = int((deadline - now).total_seconds())
        if seconds <= 0:
            self.miss("dispatch", f"deadline {deadline.isoformat()} already passed")
            return None
        waiting = [
            index
            for index, draft in enumerate(self.commands)
            if awaits_answer(draft.target, draft.type, self._view.manifests)
            # an already expired query is withheld at issue: no answer would ever wake us
            and (draft.expires_at is None or draft.expires_at > now)
        ]
        if waiting:
            pending = ", ".join(
                f"{self.commands[index].target}.{self.commands[index].type}" for index in waiting
            )
            # Nothing is dispatched yet, but the owner still reads the mission as work in line
            # (#839): keep what the held record needs — goal, entries and waiting positions.
            self.held_dispatch = HeldDispatch(
                title=answered.goal[:60],
                goal=answered.goal,
                about=self.bind((*answered.about, *copied)),
                waiting=tuple(waiting),
            )
            self.miss(
                "dispatch",
                f"held until the answers to {pending} are in; dispatch on that wake",
            )
            return None
        held = self._effect_note(answered.about)
        if held is not None:
            self.miss("dispatch", held)
            return None
        held = self.rule15.check(holds, confidence=CLAIM_CONFIDENCE)
        if held is not None:
            self.miss("dispatch", held)
            return None
        # Missions carry copied content under its true flow; HyperAgent checks the engine.
        bound = self._entry_ids((*answered.about, *holds)) or self.external_ids
        about = self.bind((*answered.about, *holds, *copied))
        # The user's answer this mission follows (#111) travels with it: what the answer showed
        # is what its effects may act on, whatever plan the model wrote around it.
        answers_to = self._answered_asks(about, ())
        self.answer_refs.extend(
            BasisRef("answer", ask_id, "the user's answer to it authorizes this mission")
            for ask_id in answers_to
        )
        sources = {
            *entry_sources(self._view.entries, (*bound, *self.woke_entries, *copied)),
            *self.answers,
        }
        watch = None
        if answered.watch is not None:
            try:
                watch = WatchSpec.model_validate(answered.watch)
                owner = self._view.entries.get(watch.owner_entry)
                if (
                    not self._view.missions.enabled
                    or owner is None
                    or not owner.active
                    or owner.is_unplaced
                    or watch.owner_entry not in about
                    or not now < watch.review_at <= watch.until
                ):
                    # An unplaced owner is not live for the Core either (rule 12); accepting it
                    # here would commit a dispatch whose prepare must refuse it (#170 review F11).
                    raise ValueError("watch needs a live bound owner and future review/lifetime")
                if not completion or not stops:
                    raise ValueError("watch needs explicit completion and stop criteria")
                if any(
                    item.task.watch is not None
                    and item.task.watch.owner_entry == watch.owner_entry
                    and item.task.lifecycle.value not in {"revoked", "completed", "failed"}
                    for item in self._view.missions.tasks
                ):
                    raise ValueError("this entry already owns a live watch; control that task")
                for clause in (*watch.matcher.clauses, *watch.matcher.except_):
                    manifest = self._view.manifests.get(clause.app or "")
                    if manifest is None or clause.event_type not in {
                        e.type for e in manifest.emits
                    }:
                        raise ValueError("watch pattern must name an event of a linked app")
                # Only included patterns source the dispatch; an exclusion is a pattern the watch
                # explicitly does not act on (#170 review F14).
                sources.update(
                    EventSource(app=clause.app, type=clause.event_type)
                    for clause in watch.matcher.clauses
                )
            except (ValueError, ValidationError) as exc:
                self.miss("dispatch watch", str(exc))
                return None
        if watch is not None:
            deadline = min(deadline, watch.until)
            seconds = int((deadline - now).total_seconds())
            if seconds <= 0:
                self.miss("dispatch watch", "watch lifetime is too short to start")
                return None
        return DispatchRequest(
            watch=watch,
            title=answered.goal[:60],
            goal=answered.goal,
            completion_criteria=completion,
            context=(ContextItem("context", answered.context),),
            stop_conditions=stops,
            budget=Budget(
                max_wall_seconds=min(
                    seconds,
                    mission_budget_seconds(self._settings.mission_seconds, answered.difficulty),
                )
            ),
            tool_scope=tuple(dict.fromkeys(answered.tools)),
            deadline=deadline,
            sources=about,
            answers_to=answers_to,
            flow_sources=sorted_sources(sources),
            sensitivity=self._view.labeller.sensitivity(sources) | self._view.missions.labels,
            difficulty=answered.difficulty,
            work=dispatch_work(
                self._view.entries,
                self._entry_ids((*answered.about, *holds)),
                text=answered.goal,
            ),
        )

    def filters(self, answered: CommanderAnswer) -> tuple[FilterOp, ...]:
        """The valid intake filter ops (ADR-0042); each dropped one is unmet with its reason."""
        ops, unmet = validate_filters(
            answered.filters,
            self._view.filters,
            ids=self._settings.ids,
            by_user=bool(USER_WAKE_KINDS.intersection(self._woke_by.kinds)),
            manifests=self._view.manifests,
        )
        for ref in unmet:
            self.unmet.append(f"{ref.ref}: {ref.note}")
            self.unmet_refs.append(ref)
        return tuple(
            replace(op, about=self.bind(op.about)) if op.op == "install" else op for op in ops
        )

    def plans(self, answered: CommanderAnswer) -> tuple[PlanOp, ...]:
        ops: list[PlanOp] = []
        for item in answered.plans:
            op, unmet = validate_op(
                self._steps_for_user(item),
                self._view.manifests,
                now=self._settings.now,
                ids=self._settings.ids,
                space=self._view.space,
            )
            for ref in unmet:
                self.unmet.append(f"{ref.ref}: {ref.note}")
                self.unmet_refs.append(ref)
            if op is None:
                continue
            # A plan on the work uses it, whatever its steps and whether or not it is held.
            self.rule15.used.update(
                self.rule15.bound(
                    op.about,
                    [step.command.args for step in op.steps if step.command is not None],
                )
            )
            # Copied content is a dependency of the decision whether or not the plan is held:
            # the entries still shaped it, and later revocation reads its relied_on. The
            # argument names travel with each step: at fire, a ``limited`` clearance drops them
            # even when the schema would keep them (the source entry may be gone by then).
            copied = tuple(
                entry_id
                for step in op.steps
                if step.kind == "effect" and step.command is not None
                for entry_id in self._content_copied(step.command.target, step.command.args)
            )
            copied_args = {
                step.step_id: self._sensitive_copied_args(step.command.target, step.command.args)
                for step in op.steps
                if step.kind == "effect" and step.command is not None
            }
            if any(step.kind == "effect" for step in op.steps):
                held = (
                    self._plan_read_only_note(op)
                    or self._effect_note(op.about)
                    or self._plan_answer_note(op)
                    or self._plan_flow_note(op, copied, copied_args)
                    or self._plan_hold_note(op)
                )
                if held is not None:
                    self.miss(f"plan {op.plan_id}", held)
                    continue
            bound = replace_about(op, self.bind(op.about))
            # The wake and the answers this plan was decided on travel with it: each later step
            # is checked against them too, not only against its entries as they are then.
            woke = entry_sources(self._view.entries, self.woke_entries) if self.woke_entries else ()
            copied_sources = entry_sources(self._view.entries, copied)
            steps = tuple(
                step.model_copy(update={"copied_args": copied_args.get(step.step_id, ())})
                if step.kind == "effect"
                else step
                for step in bound.steps
            )
            ops.append(
                bound.model_copy(
                    update={
                        "steps": steps,
                        "flow_sources": sorted_sources((*woke, *self.answers, *copied_sources)),
                    }
                )
            )
        return tuple(ops)

    def _plan_read_only_note(self, op: PlanOp) -> str | None:
        """Why a plan may not install an effect step on a read-only item, or ``None`` (#1092)."""
        for step in op.steps:
            command = step.command
            if step.kind != "effect" or command is None:
                continue
            draft = CommandAnswer(
                target=command.target,
                type=command.type,
                args=command.args,
                about=list(dict.fromkeys(op.about)),
            )
            note = self._read_only_note(draft)
            if note is not None:
                return note
        return None

    def _plan_answer_note(self, op: PlanOp) -> str | None:
        """Rule 22 (#111) for each effect step of a plan being installed or amended.

        A plan's steps run later with no model call, so the check is now, against the answer the
        mission followed: a step that would send to someone the user never named is withheld
        with the whole plan.
        """
        for step in op.steps:
            command = step.command
            if step.kind != "effect" or command is None:
                continue
            note = self._answer_note(command.args, op.about, command.target, command.type)
            if note is not None:
                return f"step {step.step_id}: {note}"
        return None

    def _plan_flow_note(
        self,
        op: PlanOp,
        copied: Iterable[str],
        copied_args: Mapping[str, tuple[str, ...]],
    ) -> str | None:
        """Rule 13 for each effect step's command of a plan being installed or amended.

        A ``limited`` clearance already reduces the step, and the check reads the form the step
        will actually fire with — the reduced arguments, minus the ones that copied content —
        not the approved originals: a value argument the fire drops must not withhold the plan.
        ``copied`` is what the steps' arguments copied when nothing is dropped: the plan carries
        those sources to its fires (``flow_sources``), so they are part of the flow checked here
        as well (#446 F8).
        """
        also = self._view.labeller.pairs(entry_sources(self._view.entries, copied))
        for step in op.steps:
            if step.kind == "effect" and step.command is not None:
                if flow_check.to_owner(step.command.target, step.command.type, self._view.space):
                    continue
                verdict = self._flow_note(
                    step.command.target,
                    step.command.type,
                    op.about,
                    step.command.args,
                    apply=False,
                    drop=copied_args.get(step.step_id, ()),
                    also=also,
                )
                note = verdict.reason
                if note is None:
                    issued = step.command.args if verdict.limited is None else verdict.limited.args
                    note = self._content_note(
                        step.command.target,
                        step.command.type,
                        self._content_copied(step.command.target, issued),
                    )
                if note is not None:
                    return f"step {step.step_id}: {note}"
        return None

    def _plan_hold_note(self, op: PlanOp) -> str | None:
        """Rule 15 for a plan's effect steps (each runs later with no model call)."""
        commands = [
            step.command
            for step in op.steps
            if step.kind == "effect"
            and step.command is not None
            and not self.rule15.exempt(step.command.target, step.command.type)
        ]
        if not commands:
            return None
        bound = self.rule15.bound(op.about, [command.args for command in commands])
        return self.rule15.check(bound, confidence=CLAIM_CONFIDENCE)

    def holding(self) -> None:
        """Rule 15's own commands: claims and asks it wants, internal claims, owed releases."""
        for wanted in self.rule15.wanted.values():
            self._issue(wanted)
        for entry_id in self.rule15.internal:
            self.holds.append(HoldChange(entry_id, "internal"))
            self._tell(entry_id, "PPMA took on work", taken_notice(self._view.entries[entry_id]))
        commanded = [change.entry_id for change in self.holds if change.kind == "release"]
        owed_releases = self.rule15.releases(self._view.work.values(), commanded)
        released = [*commanded, *(o if isinstance(o, str) else o.entry_id for o in owed_releases)]
        owed_releases += self.rule15.dropped(
            self._woke_by.plain_refs, self._view.work, self._view.plans.values(), released
        )
        for owed in owed_releases:
            if isinstance(owed, Wanted):
                self._issue(owed)
                continue
            entry = self._view.entries[owed]
            self.holds.append(HoldChange(owed, "release"))
            claim = entry.hold.claim if entry.hold is not None else None
            if claim is not None and not claim.startswith(INTERNAL_PREFIX):
                self._tell(owed, "PPMA let go of work", no_release_notice(entry))

    def _issue(self, wanted: Wanted) -> None:
        issued = self.command(
            CommandAnswer(
                target=wanted.target,
                type=wanted.type,
                args=wanted.args,
                about=[wanted.entry_id],
                confidence=wanted.confidence,
            ),
            rationale=wanted.rationale,
            fixed_text=True,
        )
        if issued:
            self.holds.append(HoldChange(wanted.entry_id, wanted.kind, len(self.commands) - 1))

    def _tell(self, entry_id: str, title: str, body: str) -> None:
        app = self._view.entries[entry_id].source_app or ""
        if not can_tell(self._view.space, app, UI_NOTIFY, self._view.manifests):
            self.notes.append(f"rule 15: {app} cannot show the user: {body}")
            return
        self.command(
            CommandAnswer(
                target=tell_target(self._view.space, app),
                type=UI_NOTIFY,
                args={"title": title, "body": body, "severity": "info"},
                about=[entry_id],
                confidence=1.0,
            ),
            rationale="core rule 15: the user is told what PPMA took or let go of",
            fixed_text=True,
        )

    def fallback(self, *, acted: bool) -> None:
        """Rule 2: a notice to each requesting app the decision sent nothing user-facing.

        A ``ui.*`` command answers the request, and so does an effect tool of the requesting app
        itself (``diet.suggest_meal`` when the user asked in diet): the app shows its own result.
        A query (``effect: none``) or a claim answers PPMA, not the user. The notice carries the
        Core's own words, never the model's review (#1008).
        """
        if USER_REQUEST_KIND not in self._woke_by.kinds:
            return
        apps = self._woke_by.requesting_apps
        if not apps:
            self.miss(UI_NOTIFY, f"rule 2: the {USER_REQUEST} wake names no requesting app")
            return
        # Fixed before the loop: a notice issued here must not change what the next one says.
        moved = acted or bool(self.commands)
        for app in apps:
            if app in self.told_for or any(self._answers_in(app, d) for d in self.commands):
                continue
            if flow_check.to_owner(app, UI_NOTIFY, self._view.space):
                # The inbox showed the request when it came (#695) and answered it from memory
                # beside its intake (ADR-0040): the user has their answer already.
                self.notes.append("rule 2: the PPMA inbox answered the request when it came")
                continue
            self.command(
                CommandAnswer(
                    target=app,
                    type=UI_NOTIFY,
                    args={
                        "title": RULE_2_TITLE,
                        "body": ACKNOWLEDGEMENT if moved else NOT_ACTED,
                        "severity": "info",
                    },
                    # Never the unplaced ones: naming them would read as rule 12's notice.
                    about=[e for e in self.woke_entries if e not in self.unplaced],
                    confidence=1.0,
                ),
                rationale=RULE_2_RATIONALE,
                fixed_text=True,
            )

    def _answers_in(self, app: str, draft: CommandDraft) -> bool:
        """Whether ``draft`` shows the user something in ``app``: a ``ui.*`` command, or one of
        the app's own tools that is neither a query nor a claim (rule 2)."""
        if draft.target != app:
            return False
        if draft.type.startswith(UI_PREFIX):
            return True
        manifests = self._view.manifests
        return (
            draft.type.startswith(f"{app}.")
            and not awaits_answer(app, draft.type, manifests)
            and holding_tool(app, draft.type, manifests) is None
        )

    def tell_unplaced(self) -> None:
        """Rule 12: a ``ui.notify`` for each entry that became unplaced in the commit that woke us
        (never again on a later wake) and that no ``ui.*`` command names."""
        by_app: dict[str, list[str]] = {}
        for entry_id in self._woke_by.newly_unplaced:
            if entry_id not in self.unplaced or entry_id in self.told:
                continue
            app = self.unplaced[entry_id].app
            if app is None or app not in self._view.manifests:
                # never another app: the notice carries the user's world (#393 review)
                self.miss(UI_NOTIFY, f"rule 12: app {app!r} the event came in is not registered")
                continue
            by_app.setdefault(app, []).append(entry_id)
        for app, entry_ids in by_app.items():
            lines = []
            for entry_id in entry_ids:
                text = self._view.entries[entry_id].claim.text
                presupposes = self.unplaced[entry_id].presupposes
                lines.append(
                    f"{text.rstrip('. ')}. It looks like a response to {presupposes}, "
                    "which PPMA has no record of."
                )
            lines.append(UNPLACED_CLOSING)
            self.command(
                CommandAnswer(
                    target=app,
                    type=UI_NOTIFY,
                    args={
                        "title": UNPLACED_TITLE,
                        "body": " ".join(lines),
                        "severity": "info",
                    },
                    about=entry_ids,
                    confidence=1.0,
                ),
                rationale=RULE_12_RATIONALE,
                # The Core's own words about the app's own entries, back to that app: rule 12 is
                # a fixed guarantee, and following those entries' links would only over-block it.
                fixed_text=True,
            )

    def tell_filters(self, ops: Sequence[FilterOp]) -> None:
        """A user's filter installed or lifted is told to the user in the Core's own words: what
        PPMA will no longer tell them, what it still will, and how to undo it (#1116)."""
        lines: list[str] = []
        about: list[str] = []
        # Changing a user's filter is a lift and an install in one answer: a lifted match the new
        # filter still holds is not "told again", the install's line says what holds now.
        held_again = [op for op in ops if op.op == "install" and op.set_by == "user"]
        for op in ops:
            if op.op == "install" and op.set_by == "user":
                line = f"I will no longer tell you about {intake.describe(op.match)}"
                if op.exceptions:
                    kept = ", ".join(intake.describe(item) for item in op.exceptions)
                    line += f"; I will still tell you about {kept}"
                lines.append(f"{line} (filter {op.filter_id}).")
                about.extend(op.about)
            elif op.op == "lift" and (found := self._view.filters.filters.get(op.filter_id)):
                if found.pinned and not any(
                    intake.holds_all(new.match, new.exceptions, found.match) for new in held_again
                ):
                    lines.append(
                        f"I will tell you about {intake.describe(found.match)} again "
                        f"(filter {op.filter_id} lifted)."
                    )
        if not lines:
            return
        if any(op.op == "install" and op.set_by == "user" for op in ops):
            lines.append("Ask me to lift it whenever you want to hear about them again.")
        # Where the user asked; the inbox when the words came from no app they use here.
        target = next(iter(self._woke_by.requesting_apps), INBOX_APP)
        self.command(
            CommandAnswer(
                target=target,
                type=UI_NOTIFY,
                args={"title": "Intake filter", "body": " ".join(lines), "severity": "info"},
                about=list(dict.fromkeys(about)),
                confidence=1.0,
            ),
            rationale=FILTER_NOTICE_RATIONALE,
            fixed_text=True,
        )

    def relied_on(self, review: str) -> tuple[str, ...]:
        keys = [entry_key(entry_id) for entry_id in self.about]
        keys.extend(entry_key(entry_id) for entry_id in sorted(self.content_dependencies))
        keys.extend(
            entry_key(entry_id)
            for entry_id in self._view.entries
            if entry_id in review and entry_key(entry_id) not in keys
        )
        keys.extend(record.key for record in self._view.work.values())
        return tuple(dict.fromkeys(keys))


def _failed_body(chosen: str | None, app: str) -> str:
    """The Core's plain-words failure notice: the app did not confirm the change the user chose
    (never a claim that nothing changed, nor the app's own error text, which is another app's data
    and often an internal code), and how to go on (#1091)."""
    what = f" (\u201c{chosen}\u201d)" if chosen else ""
    return (
        f"{app} did not confirm the change you chose{what}. "
        "Ask me to try again, or make the change yourself."
    )


def withheld_body(reason: str, app: str, type_: str) -> str:
    """The Core's plain-words notice for a withheld effect or claim (#1765): the app, the tool
    as words and the kind of check, never the reason's own text (labels, entries, values)."""
    if reason.startswith(flow_check.RULE):
        why = f"your privacy settings do not let {app} see what this needs"
    elif reason.startswith(RULE_15_WITHHELD):
        why = "someone else is already on this work"
    else:
        why = "it did not pass PPMA's checks. Why? shows which one"
    action = type_.rsplit(".", 1)[-1].replace("_", " ")
    return f"I meant to use {app}'s \u201c{action}\u201d for this, but did not: {why}."


def answered_missions(work: Iterable[WorkRecord]) -> tuple[str, ...]:
    """The entries of the dispatches whose reports the Commander sees: a report carries what its
    dispatch was decided on, so it flows with those entries (their sources, never ``ppma``)."""
    return tuple(
        entry_id
        for record in work
        if record.open and record.answer is not None and record.kind == "dispatch"
        for entry_id in record.about
    )


@dataclass(frozen=True, slots=True)
class AnswerGrant:
    """What the user's answer authorized a mission to act on (#111).

    ``asks`` are the answered ``ui.ask`` records the dispatch followed and ``entries`` what those
    answers showed: the entries the answer's own words name, or the option it picked. The model's
    plan is no part of it — not the dispatch's ``about`` (#111 review F4), and not the ask's
    ``about`` either, which the user never sees: that is ``about`` here, and it says only which
    work the rule applies to (#111 review F9). ``work`` is the record the grant came from, so an
    effect is checked against the answer of the mission it serves, never another's (#111 F10).
    """

    asks: tuple[asked.PastAsk, ...]
    entries: frozenset[str]
    about: frozenset[str] = frozenset()
    work: str = ""


def answer_grants(
    woke: Iterable[str],
    work: Mapping[str, WorkRecord],
    entries: Mapping[str, Entry],
    past: Sequence[asked.PastAsk],
) -> tuple[AnswerGrant, ...]:
    """The user's answers this decision acts on (#111), not only the ones its wake shows.

    Two sources, because a mission's effects are decided on more wakes than its report: an
    answered ``ui.ask`` that woke this decision (a direct effect on an answer is bound to what
    the answer showed, whether or not a dispatch follows it), and every dispatch still on record
    that followed an answer (``WorkRecord.answers_to``), open or answered. The dispatch one stays
    while its work is on record, so a plan installed after the answer — even while the mission
    runs, before it reports — is held to the same answer; once the work is settled the mission's
    plan was checked when installed. A dispatch woken by anything else (a request, an app's
    event, a plan) grants nothing and its effects are checked as they always were.

    What a grant permits is read from the user's side only: the entries their answer named, and
    the option they picked. Neither the dispatch's own ``about`` (#111 review F4) nor the ask's
    (#111 review F9) is authority — both are written by the model, and the user answers only the
    question text. They say which work an effect serves, so the rule can apply to it, and nothing
    else; the entries the answer itself named are what an effect may name.
    """
    found: list[AnswerGrant] = []
    seen: set[str] = set()
    asks = {ask.id: ask for ask in past}

    def grant(record: WorkRecord, ids: Iterable[str]) -> AnswerGrant | None:
        followed = tuple(asks[ask_id] for ask_id in dict.fromkeys(ids) if ask_id in asks)
        if not followed:
            return None
        shown: set[str] = set()
        scope: set[str] = set()
        for ask in followed:
            shown.update(_answer_shown(entries, ask, work))
            scope.update(ask.about)
        return AnswerGrant(
            asks=followed,
            entries=frozenset(shown),
            about=frozenset(scope),
            work=record.id,
        )

    for ref in woke:
        record = work.get(ref)
        if (
            record is None
            or record.kind != "command"
            or record.type != UI_ASK
            or record.status != "answered"
        ):
            continue
        found_grant = grant(record, (record.id,))
        if found_grant is not None:
            seen.update(ask.id for ask in found_grant.asks)
            found.append(found_grant)
    for record in work.values():
        if record.kind != "dispatch" or not record.answers_to:
            continue
        if set(record.answers_to) <= seen:
            continue
        found_grant = grant(record, record.answers_to)
        if found_grant is not None:
            seen.update(ask.id for ask in found_grant.asks)
            found.append(found_grant)
    return tuple(found)


def _answer_shown(
    entries: Mapping[str, Entry], ask: asked.PastAsk, work: Mapping[str, WorkRecord]
) -> set[str]:
    """The active entries the user's answer showed (#111): its words, or the option it picked.

    The picked option is what the user chose, so the entries it names are shown; the options the
    user did not pick are the model's wording and authorize nothing (#111 review F1). A word is
    read as a name's beginning only when it names no entry itself, so "Alex" does not reach a
    contact claimed "Alexandra" while one claimed "Alex" is active (#111 review F7).

    When the answer names no entry at all — "Yes, PPMA takes it" — what it consents to is the
    question the user read, so the entries *that* text names are shown. Only the question text:
    the ask's ``about`` is a field the user never sees and authorizes nothing (#111 review F9),
    while the question is what they answered. A question that lists candidates next to a choice
    ("Alex or Jordan?") is no wider than the answer, which names the one chosen.

    A refusal is no consent to what the question named: "No" to "Should I email Jordan?" names
    nobody, and "Yes, but not Jordan" withholds Jordan even as it agrees (#111 review F13). The
    refused words are resolved to entries the way the answer's own words are, so a refusal by one
    form withholds the entry the question names by another — "Yes, but not Sam" against a question
    about "Samantha", "not Jordan" against "jordan@example.com" (#111 review F14) — and with the
    same exact-wins rule, so a refusal of "Sam" does not withhold a "Samantha" it does not name
    while a "Sam" is active (#111 review F16) — applied among the entries the question named, so a
    short form refused while a different exact namesake is active still withholds the person the
    question named (#111 review F18).
    """
    texts = [ask.answer] if ask.answer else []
    record = work.get(ask.id)
    if record is not None and ask.option is not None and 0 <= ask.option < len(record.options):
        texts.append(record.options[ask.option])
    if not texts:
        return set()
    active = [entry for entry in entries.values() if entry.active]
    words = {entry.entry_id: _claim_words(entry) for entry in active}
    names = {entry.entry_id: _claim_names(entry) for entry in active}
    shown: set[str] = set()
    for text in texts:
        for raw, folded in _answer_words(text):
            exact = {entry_id for entry_id, claim in words.items() if folded in claim}
            if exact:
                shown.update(exact)
                continue
            if raw[:1].isupper() and len(folded) >= 3:
                shown.update(
                    entry_id
                    for entry_id, name in names.items()
                    if any(word.startswith(folded) for word in name if len(word) > len(folded))
                )
    if shown or not ask.question:
        return shown
    if any(asked.refuses(text) for text in texts):
        return shown
    asked_words = {folded for _, folded in _answer_words(ask.question)}
    asked_named = {entry_id for entry_id, claim in words.items() if claim & asked_words}
    withheld: set[str] = set()
    for text in texts:
        for raw, folded in _refused_words(text):
            exact = {entry_id for entry_id, claim in words.items() if folded in claim}
            # A refusal is resolved within what the question named: "Yes, but not Sam" against
            # "Should I invite Samantha?" withholds her even though another contact is claimed
            # "Sam", because that exact "Sam" is not someone the question named (#111 review
            # F18). Exact-wins still decides among the entries the question did name (#111
            # review F16); the space-wide set only matters when it named none of them.
            named_exact = exact & asked_named
            if named_exact:
                withheld.update(named_exact)
                continue
            prefixed = {
                entry_id
                for entry_id in (asked_named or set(words))
                for name in (names[entry_id],)
                if raw[:1].isupper()
                and len(folded) >= 3
                and any(word.startswith(folded) for word in name if len(word) > len(folded))
            }
            if prefixed:
                withheld.update(prefixed)
            elif not asked_named:
                withheld.update(exact)
    shown.update(
        entry_id
        for entry_id, claim in words.items()
        if entry_id not in withheld
        for _, folded in _answer_words(ask.question)
        if folded in claim
    )
    return shown


def sorted_sources(sources: Iterable[EventSource]) -> tuple[EventSource, ...]:
    """``sources`` once each, in a stable order."""
    return tuple(
        sorted(set(sources), key=lambda s: (s.app or "", s.type or "", s.owner_label or ""))
    )


def replace_about(op: PlanOp, about: Sequence[str]) -> PlanOp:
    """``op`` bound to ``about``."""
    return op.model_copy(update={"about": tuple(about)})


REQUEST_WAKE_KINDS = frozenset({USER_REQUEST_KIND, "surface_change"})
"""The wake kinds a request's own intake raises: a wake with any other kind may be about
something else the user should be told."""


def _claims_control(
    item: CommandAnswer, command: mission_ops.MissionCommand, view: SpaceView
) -> bool:
    """Whether ``item`` is a model notice announcing the accepted Mission control (#1569 F2/F6)."""
    if item.type != UI_NOTIFY:
        return False
    if user_target(item.target, item.type, view.manifests, view.space) != INBOX_APP:
        return False
    text = " ".join(str(item.args.get(name, "")) for name in ("title", "body"))
    if command.task_id in text:
        return True
    if CONTROL_CLAIMS[command.op].search(text) is None:
        return False
    # A bare "continue" often describes other work ("I will continue monitoring the weather"), so
    # a verbose notice must name the watch; one that says nothing else is the claim itself
    # (#170 review F15).
    context = CONTROL_CLAIM_CONTEXT.get(command.op)
    if (
        context is not None
        and context.search(text) is None
        and re.search(r"[A-Za-z]", CONTROL_CLAIMS[command.op].sub(" ", text))
    ):
        return False
    # A bare verb can describe other work ("the download stopped"): keep the notice unless it
    # names nothing else. A notice bound to surface entries, or naming another listed task, is
    # the user's answer about that work, and the Core's own feedback does not replace it.
    if item.about or item.premises:
        return False
    others = {
        shown.task.task_id for shown in view.missions.tasks if shown.task.task_id != command.task_id
    }
    return not any(other in text for other in others)


def _without_control_claims(
    commands: Sequence[CommandAnswer],
    missions: Sequence[mission_ops.MissionCommand],
    view: SpaceView,
) -> tuple[list[CommandAnswer], list[CommandAnswer]]:
    """Drop only what would announce an *accepted* Mission control (#1569 F2/F6).

    The Core issues its own "requested, not confirmed" wording, so a model ``ui.notify`` that
    names the controlled task, or claims the operation without naming other work, is removed.
    Everything else stays: ``ui.deliver_brief`` is a deliverable, unrelated notices are the
    user's answer, and a decided-but-refused proposal drops nothing at all.
    """
    if not missions:
        return list(commands), []
    kept: list[CommandAnswer] = []
    dropped: list[CommandAnswer] = []
    for item in commands:
        claimed = any(_claims_control(item, command, view) for command in missions)
        (dropped if claimed else kept).append(item)
    return kept, dropped


def _repeats_feed_answer(
    commands: Sequence[CommandDraft],
    issued_by_model: int,
    woke_by: WokeBy,
    dispatch: DispatchRequest | None,
    plans: Sequence[PlanOp],
) -> bool:
    """Whether what the Core would issue only tells the inbox again what it already answered
    (#810).

    A request from the request box is answered from memory in the feed (ADR-0040). On its own
    wake, a decision whose every *issued* move is a model-written ``ui.notify`` or
    ``ui.deliver_brief`` to the inbox makes no move but a second answer, which may contradict the
    first. It is judged after validation: a sibling move the Core withheld does not let the
    repeat out (#815 review F1), and a Core notice (rules 12 and 15) is never dropped.
    """
    if not woke_by.answered_only or not set(woke_by.kinds) <= REQUEST_WAKE_KINDS:
        return False
    if not commands or dispatch is not None or plans or len(commands) != issued_by_model:
        return False
    return all(
        draft.type in (UI_NOTIFY, UI_DELIVER_BRIEF) and draft.target == INBOX_APP
        for draft in commands
    )


def assemble(
    space_view: SpaceView,
    woke_by: WokeBy,
    answer: CommanderAnswer,
    *,
    cost: Cost,
    settings: Settings,
    withheld: Sequence[Withheld] = (),
    coverage: ReadCoverage | None = None,
) -> CommandProposal:
    """The proposal for ``answer`` over ``space_view``.

    ``withheld`` is what a retried ask left out to fit the engine's clearance (#447): named in
    the basis, never its content. ``coverage`` is what that ask put in front of the model, when it
    can say (handoff §6.1, #1767): an entry it only listed in the menu is not read, and an effect
    that relies on it is withheld rather than acted on (A10-A12)."""
    work = _Assembly(space_view, woke_by, settings, coverage)
    missions, mission_notes = mission_ops.validate(
        answer.missions, space_view.missions, fast=settings.fast
    )
    for note in mission_notes:
        work.miss("mission control", note)
    # Remove optimistic model notices before issuing anything: later Core commands carry
    # position-based holder links, so deleting issued drafts would corrupt their indices.
    # Only an accepted control narrows the answer; a refused one leaves unrelated notices.
    commands, claimed = _without_control_claims(answer.commands, missions, space_view)
    for dropped in claimed:
        work.miss(
            f"{dropped.target}.{dropped.type}",
            "mission control: not sent; it announces the requested control before Core "
            "confirmation, and the Core sends its own result",
        )
    work.issue_commands(commands)
    # The Core's own notice for a withheld effect is issued in there too: not the model's (#1783).
    issued_by_model = len(work.model_drafts)
    dispatch = work.dispatch(answer.dispatch)
    plans = work.plans(answer)
    filter_ops = work.filters(answer)
    work.holding()
    work.tell_failed()
    work.fallback(acted=bool(dispatch is not None or plans or filter_ops or missions))
    work.tell_unplaced()
    if not missions and _repeats_feed_answer(
        work.commands, issued_by_model, woke_by, dispatch, plans
    ):
        # Recorded as unmet, so the decision's explanation shows what was not sent and why.
        for draft in work.commands:
            work.miss(
                f"{draft.target}.{draft.type}",
                "rule 2: the PPMA inbox already answered this request in the feed; not told twice",
            )
        work.commands.clear()
    if answer.missions and not settings.fast:
        # A model cannot announce a stop before Core validation and execution confirmation.
        work.command(
            CommandAnswer(
                target=INBOX_APP,
                type=UI_NOTIFY,
                args={
                    "title": "Mission control",
                    "body": "PPMA is checking the requested control; execution is not confirmed.",
                    "severity": "info",
                },
                confidence=1.0,
            ),
            rationale=mission_ops.NOTICE_REASON,
            fixed_text=True,
            core_notice=True,
        )
    # After the repeat check: the Core's exact words on the filter replace a model's "Noted".
    work.tell_filters(filter_ops)
    for wanted in answer.unmet:
        if wanted.strip():
            work.miss("wanted", wanted.strip())
    acts = bool(work.commands or dispatch is not None or plans or filter_ops or missions)
    silence = answer.silence.strip() if answer.silence and answer.silence.strip() else None
    if silence is not None and acts:
        work.notes.append(f"silence ignored, something is issued: {silence}")
        silence = None
    review = answer.review.strip()
    if work.notes:
        review = f"{review} [{'; '.join(work.notes)}]" if review else "; ".join(work.notes)
    basis: list[BasisRef] = [BasisRef("memory", entry_id) for entry_id in work.about]
    basis.extend(item.basis() for item in withheld)
    basis.extend(BasisRef("plugin", ref) for ref in space_view.plugin_refs)
    basis.extend(work.unmet_refs)
    basis.extend(work.answer_refs)
    basis.extend(
        BasisRef(
            "mission",
            item.task_id,
            f"{item.op} at revision {item.task_revision}, epoch {item.owner_epoch}",
        )
        for item in missions
    )
    basis.extend(work.rule15.refs)
    basis.extend(cost.refs())
    return CommandProposal(
        review=review,
        commands=tuple(work.commands),
        unmet=tuple(work.unmet),
        dispatch=dispatch,
        held_dispatch=work.held_dispatch,
        plans=plans,
        filters=filter_ops,
        missions=missions,
        mission_notes=mission_notes,
        silence=silence,
        basis=tuple(basis),
        cost=cost,
        relied_on=work.relied_on(answer.review),
        plugin_refs=space_view.plugin_refs,
        about=tuple(work.about),
        work=tuple(space_view.work.values()),
        flow_pending=tuple(work.flow_pending),
        holds=tuple(work.holds),
    )


def assemble_failed_outcome(
    space_view: SpaceView,
    woke_by: WokeBy,
    *,
    settings: Settings,
    reason: str,
    refusal: Refusal | None = None,
) -> CommandProposal | None:
    """A proposal delivering the guaranteed failure notice when decide fails (#1101).

    Rule 18 sends a plain-words notice for a failed command the user chose through an answer.
    When the Commander's decide ask fails (e.g. time budget, exception) on an outcome wake,
    delivering the failure notice must not depend on the model answering.
    """
    if not {"outcome", "answer"}.intersection(woke_by.kinds):
        return None
    work = _Assembly(space_view, woke_by, settings)
    work.tell_failed()
    if not work.commands:
        return None
    basis: list[BasisRef] = [BasisRef("memory", entry_id) for entry_id in work.about]
    basis.extend(BasisRef("plugin", ref) for ref in space_view.plugin_refs)
    basis.append(BasisRef("failure", "command.decide", reason))
    if refusal is not None:
        basis.append(BasisRef("refusal", refusal.engine, refusal.note()))
    basis.extend(work.unmet_refs)
    basis.extend(Cost().refs())
    review = f"failed decide notice [{'; '.join(work.notes)}]" if work.notes else ""
    return CommandProposal(
        review=review,
        commands=tuple(work.commands),
        unmet=tuple(work.unmet),
        basis=tuple(basis),
        plugin_refs=space_view.plugin_refs,
        about=tuple(work.about),
        work=tuple(space_view.work.values()),
        relied_on=work.relied_on(""),
        refusal=refusal,
        flow_pending=tuple(work.flow_pending),
        holds=tuple(work.holds),
    )


__all__ = [
    "MAX_ASKS_IN_ROW",
    "RULE_2_RATIONALE",
    "RULE_12_RATIONALE",
    "USER_REQUEST_KIND",
    "Settings",
    "assemble",
    "assemble_failed_outcome",
]
