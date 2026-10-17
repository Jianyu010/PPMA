"""Identity: when a record names the same thing as an entry (spec §6.3, #389).

A category's ``identity_hint`` names the fields that identify one thing of that category. Two
records whose hint fields match after normalisation name the same thing whatever their wording,
so the Ingestor can reinforce the entry already held instead of observing a duplicate. This is
pure: it reads categories and entries, never a model's answer, and imports only from the surface.
"""

import json
from collections.abc import Iterable, Mapping

from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Entry, JsonValue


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
    key: list[str] = []
    for field in category.identity_hint:
        normalised = _normalise(data.get(field))
        if normalised is None:
            return None
        key.append(normalised)
    return tuple(key)


def find_same(
    entries: Iterable[Entry], category: Category, data: Mapping[str, JsonValue]
) -> Entry | None:
    """The active entry of ``category`` naming the same thing as ``data``, if any.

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
    ]
    if not matches:
        return None
    return min(matches, key=lambda entry: (-entry.confidence, entry.entry_id))
