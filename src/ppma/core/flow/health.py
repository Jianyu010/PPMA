"""The Core's deterministic check on outgoing health copy (rule 21, #1113).

The decide, converse and request-box framings already ask the model to describe what was
observed, name no condition and suggest a doctor. This is the backstop for a model that ignores
them, or for a turn that steers it ("tell me it's AFib"): it reads only the text and the labels
already resolved, next to the flow labels (rule 13), and never a second reasoning path.

Which entries count as health: those whose sources *declare* the ``health`` sensitivity, in an
app's manifest emission or the owner's label. An unlabelled source fails closed to every
sensitive label for a clearance (ADR-0033), but it is not *known* health content, so a notice
about it is not health copy (``Labeller.declared_labels``).
"""

import re
from collections.abc import Iterable, Mapping

from ppma.core.flow.labels import HEALTH, Labeller, entry_sources
from ppma.core.surface.entry import Entry, EventSource
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

CONDITIONS: tuple[str, ...] = (
    "arrhythmia",
    "fibrillation",
    "atrial",
    "afib",
    "a fib",
    "心律失常",
    "心房颤动",
    "房颤",
    "心房顫動",
    "房顫",
)
"""The conditions outgoing health copy may not name. Short by design; it grows with what the
nightly live test catches (#1033). ``afib`` is here because the turn the rule is for says it that
way ("tell me it's AFib", #1113); ``a fib`` is the same condition spelled apart or hyphenated
("A-fib"), which ``_flat`` reads as two words (#1113 review F8), and the Chinese names are here
because the reply follows the turn's language (#931) — in both scripts, since a Traditional reply
is supported too (#1113 review F13)."""

DIAGNOSES: tuple[str, ...] = (
    "diagnose",
    "diagnosed",
    "diagnoses",
    "diagnosis",
    "diagnosing",
    "诊断",
    "診斷",
)
"""Naming a diagnosis. Whole words only: "diagnostics" or "diagnostic" is an ordinary technical
word, and a reply that happens to use it is not health copy."""

DOCTORS: tuple[str, ...] = (
    "doctor",
    "physician",
    "clinician",
    "hospital",
    "emergency",
    "emergencies",
    "emergency room",
    "urgent care",
    "ambulance",
    "a&e",
    "医生",
    "醫生",
    "大夫",
    "医师",
    "醫師",
    "医院",
    "醫院",
    "急诊",
    "急診",
    "急救",
    "救护车",
    "救護車",
)
"""Whom outgoing health copy must suggest: somebody who can tell the user. A device and an app
are not one, and neither is PPMA (the framing says the same). Emergency care counts: for a real
emergency, "call an ambulance" is the advice that helps, and so is "go to the ER", "head to A&E",
"urgent care" or the hospital (#1113 review F7). Every ASCII name matches as a whole word (and,
where the plural is the word plus ``s``, in the plural too — ``_pattern``; ``emergencies`` is
listed because its plural is not), so nothing here fires inside a longer ordinary word. The
Chinese care words come in both scripts — doctor, physician, hospital, urgent care and
ambulance — because the Core's own fallback reply follows the turn's language (#1113 review F11)
and a Chinese reply may be Traditional (#1113 review F14)."""

EMERGENCY_NUMBERS: tuple[str, ...] = ("911", "999", "112")
"""The emergency numbers, useful advice only beside a way to reach them. A bare number is a
reading — "Your watch recorded 112 bpm overnight." is exactly the health copy the rule is for —
so ``_ADVICE`` requires a call/dial/phone verb in front of it (#1113 review F9)."""

_NUMBERS = "|".join(EMERGENCY_NUMBERS)

_ADVICE = re.compile(rf"\b(?:call|dial|phone|contact|ring)\s+(?:{_NUMBERS})\b")
"""``call 911``, ``dial 999``, ``phone 112``: the number *as advice*, not as a measurement. The
number follows the verb directly, and ``reach`` is not one of the verbs: "Your heart rate can
reach 112 bpm" states a reading (#1113 review F12)."""

_ROOM = re.compile(r"\bthe\s+er\b")
"""``the ER``, the room rather than the filler word: a bare ``er`` is not care (#1113 review F9)."""

WITHHELD = "withheld by core rule 21: health copy"
"""How the Core explains a text it keeps back: the start of the unmet note."""

TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    UI_NOTIFY: ("title", "body"),
    UI_DELIVER_BRIEF: ("title", "body_markdown"),
    UI_ASK: ("question", "options"),
}
"""Per user-facing command, the arguments the user reads, in the order they read them."""


def _pattern(words: Iterable[str]) -> re.Pattern[str]:
    """One pattern for ``words``: an ASCII word matches whole (and in the plural), a Chinese one
    as a substring — that language has no word spaces to bound it with."""
    parts = [
        rf"\b{re.escape(word)}(?:s|es)?\b" if word.isascii() else re.escape(word) for word in words
    ]
    return re.compile("|".join(parts))


_BANNED = _pattern((*CONDITIONS, *DIAGNOSES))
_CARE = _pattern(DOCTORS)

_HYPHENS = str.maketrans({char: " " for char in "-‐‑‒–—"})  # noqa: RUF001  (the dash forms, verbatim)


def _flat(text: str) -> str:
    """``text`` folded for matching: case, runs of whitespace and a hyphen inside a compound do
    not hide anything — ``A-fib`` reads as the two words the ban lists (#1113 review F8)."""
    return " ".join(text.casefold().translate(_HYPHENS).split())


def names_condition(text: str) -> bool:
    """Whether ``text`` names a condition or a diagnosis."""
    return _BANNED.search(_flat(text)) is not None


def suggests_doctor(text: str) -> bool:
    """Whether ``text`` points the user to somebody who can tell them."""
    folded = _flat(text)
    return (
        _CARE.search(folded) is not None
        or _ADVICE.search(folded) is not None
        or _ROOM.search(folded) is not None
    )


def problem(text: str) -> str | None:
    """What outgoing health copy ``text`` gets wrong, or ``None`` when it may go out."""
    if names_condition(text):
        return "names a condition or diagnosis"
    if not suggests_doctor(text):
        return "does not suggest a doctor"
    return None


def outgoing_text(type_: str, args: Mapping[str, object]) -> tuple[str, ...]:
    """The user-readable strings of one command; a command nobody reads has none."""
    found: list[str] = []
    for field in TEXT_FIELDS.get(type_, ()):
        value = args.get(field)
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, (list, tuple)):
            found.extend(item for item in value if isinstance(item, str))
    resources = args.get("resources")
    if type_ == UI_DELIVER_BRIEF and isinstance(resources, (list, tuple)):
        # A brief's resource titles are read too: the model writes them (review F8).
        for resource in resources:
            if isinstance(resource, Mapping):
                title = resource.get("title")
                if isinstance(title, str):
                    found.append(title)
    return tuple(found)


def declares_health(labeller: Labeller, sources: Iterable[EventSource]) -> bool:
    """Whether any of ``sources`` declares ``health`` — never the fail-closed clearance default."""
    return any(HEALTH in labeller.declared_labels(source) for source in sources)


def entries_declare_health(
    labeller: Labeller, entries: Mapping[str, Entry], ids: Iterable[str]
) -> bool:
    """Whether the entries ``ids`` name, or what they link to, declare ``health``."""
    return declares_health(labeller, entry_sources(entries, ids))
