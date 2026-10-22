"""Rule 19: an app's changed report takes back what the user said against it (#1143).

The user's correction of an app's record, or a wish to change what the app holds, stands beside
the record, linked ``contradicts`` (rule 10; ``challenges`` marks the record while the user's
claim is the newer one). When that app later states the record anew (a changed claim, or a new
record that replaced it), the app has reported a change since: the user's entry gives way to it
(primitives rule 11, ``give_way``), deterministically, whatever the model answered. An app that
restates the record unchanged adds evidence only, so the user's correction keeps prevailing.
"""

from collections.abc import Collection, Mapping

from ppma.core.surface.entry import Entries, Entry, LinkKind, Origin
from ppma.core.surface.primitives import Actor, NotAuthorized, give_way


def _stated_now(entry: Entry, before: Mapping[str, Entry], actor: Actor) -> bool:
    """Whether ``actor``'s event stated ``entry``, an app's record, anew."""
    if not entry.active or entry.origin is not Origin.APP or entry.source_app != actor.source_app:
        return False
    old = before.get(entry.entry_id)
    return entry.times.stated == actor.at and (old is None or old.claim != entry.claim)


def _replaced_into(entries: Entries, entry: Entry, record_id: str) -> bool:
    """Whether ``entry`` is ``record_id`` or was replaced, through a chain, by it."""
    seen: set[str] = set()
    current: Entry | None = entry
    while current is not None and current.entry_id not in seen:
        if current.entry_id == record_id:
            return True
        seen.add(current.entry_id)
        nxt = current.lifecycle.replaced_by
        current = None if nxt is None else entries.get(nxt)
    return False


def _contradicting(entries: Entries, record_id: str) -> list[str]:
    """The active user entries joined by ``contradicts`` to ``record_id`` or a record it
    replaced, whichever side holds the link (#1162 F5), in id order."""
    record = entries[record_id]
    # Only the app's records are its lineage, never a user entry retired into it (#1168 F1).
    chain = {
        e.entry_id
        for e in entries.values()
        if e.origin is Origin.APP
        and e.source_app == record.source_app
        and _replaced_into(entries, e, record_id)
    }
    found: set[str] = set()
    for entry in entries.values():
        for link in entry.links:
            if link.kind is not LinkKind.CONTRADICTS:
                continue
            if entry.entry_id in chain:
                found.add(link.to)
            elif link.to in chain:
                found.add(entry.entry_id)
    return [
        entry_id
        for entry_id in sorted(found)
        if (user := entries.get(entry_id)) is not None
        and user.active
        and user.origin is Origin.USER
    ]


def yield_to_app(
    entries: Entries, before: Mapping[str, Entry], actor: Actor, changed: Collection[str]
) -> list[str]:
    """Rule 19 for one app event; rationale lines (none when nothing gave way).

    ``changed`` are the ids this run created or changed (``Surfaces.changed_ids``): only one of
    them can have been stated anew, so no event scans every entry for its records (#1162 F6).
    """
    if actor.user or actor.core or actor.source_app is None:
        return []
    records = [
        entry_id
        for entry_id in changed
        if (entry := entries.get(entry_id)) is not None and _stated_now(entry, before, actor)
    ]
    lines: list[str] = []
    for record_id in records:
        for entry_id in _contradicting(entries, record_id):
            try:
                give_way(entries, actor, entry_id, record_id)
            except NotAuthorized:
                continue  # stated after the record
            lines.append(
                f"rule 19: {entry_id} gave way to {record_id}: "
                f"{actor.source_app} reported a change since"
            )
    return lines
