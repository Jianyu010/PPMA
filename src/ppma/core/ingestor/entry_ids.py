"""Repair a near-miss entry id in a model's verb application (#961).

During intake a model sometimes names an existing entry id that is almost right: a trailing
``:1``, a different case, or a single inserted, removed or substituted character. The user's
words must not be lost to a typo, so before a verb applies its args are repaired to the single
existing entry the value is a near miss of. An ambiguous value (zero or two or more candidates
within the edit distance) is left untouched and the verb is dropped as before. Everything here is
pure: the input application is never mutated.
"""

from collections.abc import Collection

from ppma.core.surface.entry import JsonValue
from ppma.core.surface.verb_types import Verb, VerbApplication

MAX_DISTANCE = 2
"""How many single-character edits still count as a near miss."""


def _distance(left: str, right: str, *, limit: int) -> int:
    """Bounded Levenshtein distance; returns ``limit + 1`` once the distance exceeds it."""
    if abs(len(left) - len(right)) > limit:
        return limit + 1
    previous = list(range(len(right) + 1))
    for i, char_left in enumerate(left, start=1):
        current = [i]
        for j, char_right in enumerate(right, start=1):
            cost = 0 if char_left == char_right else 1
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def _normalise(value: str) -> str:
    """Strip whitespace, drop a trailing ``:<n>`` counter, then uppercase.

    Only a numeric suffix after the last colon is a counter: ``<idA>:<idB>`` is not cut to
    ``idA``, and a colon inside an id stays one edit away from the real id.
    """
    text = value.strip()
    prefix, sep, suffix = text.rpartition(":")
    if sep and prefix and suffix.isdigit():
        text = prefix
    return text.upper()


def repair_id(value: str, known: Collection[str]) -> str | None:
    """The single known id ``value`` is a near miss of, or ``None``.

    ``None`` when ``value`` is already known (nothing to repair) or when zero or two or more
    known ids are within ``MAX_DISTANCE`` edits. Both sides are compared uppercased, so a stored id
    of any case matches; the known id that equals the normalised form (whitespace trimmed, a
    trailing ``:n`` dropped) up to case is returned directly, if it is the only one.
    """
    if value in known:
        return None
    normalised = _normalise(value)
    if not normalised:
        return None
    same = [candidate for candidate in known if candidate.upper() == normalised]
    if same:
        return same[0] if len(same) == 1 else None
    matches = [
        candidate
        for candidate in known
        if _distance(normalised, candidate.upper(), limit=MAX_DISTANCE) <= MAX_DISTANCE
    ]
    return matches[0] if len(matches) == 1 else None


def _repair_links(
    links: list[JsonValue], known: Collection[str]
) -> tuple[list[JsonValue], list[str]]:
    """Repair each dict link's ``to`` that is a near miss of exactly one known id."""
    repaired: list[JsonValue] = []
    notes: list[str] = []
    for link in links:
        if isinstance(link, dict):
            target = link.get("to")
            if isinstance(target, str) and target not in known:
                fixed = repair_id(target, known)
                if fixed is not None:
                    link = {**link, "to": fixed}
                    notes.append(f"repaired entry id {target!r} to {fixed!r}")
        repaired.append(link)
    return repaired, notes


def repair_application(
    application: VerbApplication, verb: Verb, known: Collection[str]
) -> tuple[VerbApplication, tuple[str, ...]]:
    """Repair near-miss entry ids in ``application``'s args; return it and the notes.

    ``known`` is the ids the model could have been shown. An argument of type ``entry_id`` whose
    value is a string not in ``known`` is repaired, and so is each ``to`` of a ``links`` list of
    dicts. Every other argument is left untouched and the input is never mutated.
    """
    updates: dict[str, JsonValue] = {}
    notes: list[str] = []
    for spec in verb.args:
        if spec.name not in application.args:
            continue
        value = application.args[spec.name]
        if spec.type == "entry_id" and isinstance(value, str) and value not in known:
            fixed = repair_id(value, known)
            if fixed is not None:
                updates[spec.name] = fixed
                notes.append(f"repaired entry id {value!r} to {fixed!r}")
        elif spec.type == "links" and isinstance(value, list):
            links, link_notes = _repair_links(value, known)
            if link_notes:
                updates[spec.name] = links
                notes.extend(link_notes)
    if not updates:
        return application, ()
    return application.model_copy(update={"args": {**application.args, **updates}}), tuple(notes)
