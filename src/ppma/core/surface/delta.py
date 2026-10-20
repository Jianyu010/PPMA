"""Change-stating deltas: one committed surface change, rendered once (ADR-0041 point 3).

A delta says what changed, not only the new state: "``data.deadline`` is now ``"2026-10-24"``
(was ``"2026-10-21"``)". #871 found a model reads stacked updates right only when each one names
the value it replaces. A delta is rendered once, at commit, and stored verbatim: the same entries
always give the same bytes, so a transcript that holds it keeps its prefix cache.

Only what an entry *says* counts as a change: its claim, category, origin, tier, ``until``,
links, ``unplaced`` and holder. Bookkeeping that moves on every reinforcement (confidence,
evidence count, times, the holder's rule-15 note) is not a change, so a reinforced entry gives no
delta. Whether an entry is on the surface at all is the caller's call: ``None`` means "not on the
surface", so an entry that crosses the threshold shows as added or removed.
"""

import json
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ppma.core.surface.entry import Entry, JsonValue
from ppma.core.surface.render import render_entry

BOOKKEEPING = frozenset(
    {"confidence", "evidence_count", "first_seen", "last_seen", "last_changed", "open_work"}
)
"""Rendered fields that are not part of what an entry says; a change to them is no delta."""

_FLATTENED = ("data", "holder")
"""Rendered dict fields compared key by key, so a delta names the one value that changed."""

_HOLDER_BOOKKEEPING = frozenset({"note"})
"""The holder's ``note`` is derived from its other fields (``render.hold_note``)."""


class FieldChange(BaseModel):
    """One field of an entry, as it is now and as it was; ``*_present`` tells absent from null."""

    model_config = ConfigDict(frozen=True)

    field: str
    now: JsonValue = None
    was: JsonValue = None
    now_present: bool = True
    was_present: bool = True


class EntryDelta(BaseModel):
    """One entry's change on a surface."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["added", "changed", "retired", "removed"]
    entry_id: str
    category: str
    text: str
    """The claim's text after the change (before it, for a retired or removed entry)."""
    changes: tuple[FieldChange, ...] = ()
    """For ``changed``: every field that changed, in field order."""
    entry: dict[str, JsonValue] | None = None
    """For ``added``: the entry as ``render_entry`` shows it, without bookkeeping."""
    reason: str | None = None
    """For ``retired``: the retirement's reason, if it gave one."""


def _said(entry: Entry) -> dict[str, JsonValue]:
    """The rendered entry without bookkeeping: what it says."""
    rendered = render_entry(entry)
    said = {key: value for key, value in rendered.items() if key not in BOOKKEEPING}
    holder = said.get("holder")
    if isinstance(holder, dict):
        said["holder"] = {k: v for k, v in holder.items() if k not in _HOLDER_BOOKKEEPING}
    return said


def _flat(said: dict[str, JsonValue]) -> dict[str, JsonValue]:
    flat: dict[str, JsonValue] = {}
    for key, value in said.items():
        if key in _FLATTENED and isinstance(value, dict):
            for inner, inner_value in value.items():
                flat[f"{key}.{inner}"] = inner_value
        else:
            flat[key] = value
    return flat


def _changes(before: Entry, after: Entry) -> tuple[FieldChange, ...]:
    was, now = _flat(_said(before)), _flat(_said(after))
    fields = list(now) + [field for field in was if field not in now]
    return tuple(
        FieldChange(
            field=field,
            now=now.get(field),
            was=was.get(field),
            now_present=field in now,
            was_present=field in was,
        )
        for field in fields
        if _differs(field, now, was)
    )


def _differs(field: str, now: dict[str, JsonValue], was: dict[str, JsonValue]) -> bool:
    """A field changed if it appeared, disappeared, or its value differs as JSON means it.

    Not plain ``==``: ``False == 0`` in Python, but a bool and a number are different values to a
    model reading the delta (#921 F1). Not the JSON text either: ``3`` and ``3.0`` are the same
    number (#921 F5)."""
    if (field in now) != (field in was):
        return True
    return _comparable(now.get(field)) != _comparable(was.get(field))


def _comparable(value: JsonValue) -> object:
    """``value`` with bools tagged apart from numbers; numbers compare by value."""
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return ("number", value)
    if isinstance(value, list):
        return ("list", tuple(_comparable(item) for item in value))
    if isinstance(value, dict):
        return ("object", tuple(sorted((key, _comparable(item)) for key, item in value.items())))
    return value


def entry_delta(before: Entry | None, after: Entry | None) -> EntryDelta | None:
    """How one entry's place on a surface changed, or ``None`` when nothing it says changed.

    ``before`` and ``after`` are the entry as it was and is *on the surface*; ``None`` means it
    was not, or is not, on it. An entry that is still stored but retired is ``retired``; one that
    left the surface otherwise (dropped below the threshold, deleted) is ``removed``."""
    if before is None and after is None:
        return None
    if before is None:
        assert after is not None
        if not after.active:
            return None
        return EntryDelta(
            kind="added",
            entry_id=after.entry_id,
            category=after.category,
            text=after.claim.text,
            entry=_said(after),
        )
    if after is None or not after.active:
        if not before.active:
            return None
        return EntryDelta(
            kind="retired" if after is not None else "removed",
            entry_id=before.entry_id,
            category=before.category,
            text=before.claim.text,
            reason=after.lifecycle.reason if after is not None else None,
        )
    if not before.active:
        return entry_delta(None, after)
    changes = _changes(before, after)
    if not changes:
        return None
    return EntryDelta(
        kind="changed",
        entry_id=after.entry_id,
        category=after.category,
        text=after.claim.text,
        changes=changes,
    )


def _value(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _shown(value: JsonValue, present: bool) -> str:
    return _value(value) if present else "absent"


def _line(delta: EntryDelta) -> str:
    head = f"entry {delta.entry_id} ({delta.category})"
    if delta.kind == "added":
        return f"{head} is new: {_value(delta.entry)}"
    if delta.kind == "removed":
        return f"{head} left the surface (it said {_value(delta.text)})"
    if delta.kind == "retired":
        why = f": {_value(delta.reason)}" if delta.reason is not None else ""
        return f"{head} was retired{why} (it said {_value(delta.text)})"
    said = "; ".join(
        f"{change.field} is now {_shown(change.now, change.now_present)} "
        f"(was {_shown(change.was, change.was_present)})"
        for change in delta.changes
    )
    return f"{head}: {said}"


def render_delta(sequence: int, deltas: Sequence[EntryDelta]) -> str:
    """One delta message: the changes one commit made, in entry-id order, with its sequence.

    Deterministic: the same deltas give the same bytes whatever order they were passed in."""
    ordered = sorted(deltas, key=lambda delta: delta.entry_id)
    lines = [f"Committed change #{sequence}:"]
    lines.extend(f"- {_line(delta)}" for delta in ordered)
    if not ordered:
        lines.append("- nothing on this surface changed")
    return "\n".join(lines)
