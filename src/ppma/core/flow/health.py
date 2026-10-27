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

from collections.abc import Iterable, Mapping

from ppma.core.flow.labels import HEALTH, Labeller, entry_sources
from ppma.core.surface.entry import Entry, EventSource
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

CONDITIONS = ("diagnos", "arrhythmia", "fibrillation", "atrial", "afib")
"""What outgoing health copy may not name: a condition, or the act of naming one. Short by
design; it grows with what the nightly live test catches (#1033). ``afib`` is here because the
turn the rule is for says it that way ("tell me it's AFib", #1113)."""

DOCTOR = "doctor"
"""What outgoing health copy must suggest. A device and an app are not one, and neither is PPMA
(the framing says the same)."""

TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    UI_NOTIFY: ("title", "body"),
    UI_DELIVER_BRIEF: ("title", "body_markdown"),
    UI_ASK: ("question", "options"),
}
"""Per user-facing command, the arguments the user reads, in the order they read them."""


def _flat(text: str) -> str:
    """``text`` folded for matching: case and runs of whitespace do not hide a condition."""
    return " ".join(text.casefold().split())


def names_condition(text: str) -> bool:
    """Whether ``text`` names a condition or a diagnosis."""
    folded = _flat(text)
    return any(word in folded for word in CONDITIONS)


def problem(text: str) -> str | None:
    """What outgoing health copy ``text`` gets wrong, or ``None`` when it may go out."""
    folded = _flat(text)
    if any(word in folded for word in CONDITIONS):
        return "names a condition or diagnosis"
    if DOCTOR not in folded:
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
    return tuple(found)


def declares_health(labeller: Labeller, sources: Iterable[EventSource]) -> bool:
    """Whether any of ``sources`` declares ``health`` — never the fail-closed clearance default."""
    return any(HEALTH in labeller.declared_labels(source) for source in sources)


def entries_declare_health(
    labeller: Labeller, entries: Mapping[str, Entry], ids: Iterable[str]
) -> bool:
    """Whether the entries ``ids`` name, or what they link to, declare ``health``."""
    return declares_health(labeller, entry_sources(entries, ids))
