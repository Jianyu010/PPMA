"""Identity: when a record names the same thing as an entry (spec §6.3, #389).

A category's ``identity_hint`` names the fields that identify one thing of that category. Two
records whose hint fields match after normalisation name the same thing whatever their wording,
so the Ingestor can reinforce the entry already held instead of observing a duplicate, unless
another field both carry differs: a second lunch with its own kcal, or a fact whose value moved, is
a new observation that shares the identity, not more evidence for the old one. This is
pure: it reads categories and entries, never a model's answer, and imports only from the surface.
"""

import json
from collections.abc import Iterable, Mapping

from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Entry, JsonValue

WORK_FIELD = "work"
"""The hint field naming a piece of an app's work by its URI (ADR-0039): it identifies alone."""


def _normalise(value: JsonValue) -> str | None:
    """One hint field's normalised string, or None when it cannot identify a thing."""
    if isinstance(value, str):
        return " ".join(value.split()).casefold() or None
    if isinstance(value, bool | int | float):
        return json.dumps(value)
    return None


def identity_key(category: Category, data: Mapping[str, JsonValue]) -> tuple[str, ...] | None:
    """The normalised identity ``data`` gives under ``category``'s hint, or None when unusable.

    None when the category names no hint or any hint field is missing or unusable (null, an empty
    string, a list or a dict). Otherwise one normalised string per hint field, in hint order.
    """
    if not category.identity_hint:
        return None
    if WORK_FIELD in category.identity_hint:
        # A piece of an app's work is named by its URI alone (ADR-0039); without one, the
        # other hint fields identify it.
        work = _normalise(data.get(WORK_FIELD))
        if work is not None:
            return (WORK_FIELD, work)
    key: list[str] = []
    for field in category.identity_hint:
        if field == WORK_FIELD:
            continue
        normalised = _normalise(data.get(field))
        if normalised is None:
            return None
        key.append(normalised)
    return tuple(key)


def _comparable(value: JsonValue) -> str:
    """A field's value as compared across records: normalised scalars, canonical JSON otherwise."""
    normalised = _normalise(value)
    if normalised is not None:
        return normalised
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def differs(
    category: Category, data: Mapping[str, JsonValue], other: Mapping[str, JsonValue]
) -> bool:
    """Whether a field outside the hint that both ``data`` and ``other`` carry has another value."""
    shared = (set(data) & set(other)) - set(category.identity_hint)
    return any(_comparable(data[field]) != _comparable(other[field]) for field in shared)


def find_held(
    entries: Iterable[Entry], category: Category, data: Mapping[str, JsonValue]
) -> Entry | None:
    """The active entry of ``category`` carrying a holder record for the work ``data`` names.

    Only under a category whose hint names ``work`` (ADR-0039): held work is one entry, and
    whatever else a record says about it is evidence for that entry (#792).
    """
    if WORK_FIELD not in category.identity_hint:
        return None
    work = _normalise(data.get(WORK_FIELD))
    if work is None:
        return None
    return next(
        (
            entry
            for entry in entries
            if entry.active
            and entry.category == category.name
            and entry.hold is not None
            and _normalise(entry.hold.work) == work
        ),
        None,
    )


def find_same(
    entries: Iterable[Entry], category: Category, data: Mapping[str, JsonValue]
) -> Entry | None:
    """The active entry of ``category`` naming the same thing as ``data``, if any.

    Same identity key, and no other shared field with a different value (``differs``).

    A ``work`` URI identifies alone (ADR-0039), so ``(owner, what)`` need not match then.

    Several matches tie-break by highest confidence, then smallest ``entry_id``.
    """
    key = identity_key(category, data)
    if key is None:
        return None
    matches = [
        entry
        for entry in entries
        if entry.active
        and entry.category == category.name
        and identity_key(category, entry.claim.data) == key
        and not differs(category, data, entry.claim.data)
    ]
    if not matches:
        return None
    return min(matches, key=lambda entry: (-entry.confidence, entry.entry_id))
