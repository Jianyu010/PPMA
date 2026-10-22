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


class _Index:
    """One pass over the entries per run (#1170): who replaced into whom, and who contradicts
    whom, so each record stated anew looks its challengers up instead of scanning entries."""

    def __init__(self, entries: Entries) -> None:
        self.predecessors: dict[str, set[str]] = {}
        self.contradicts: dict[str, set[str]] = {}
        for entry in entries.values():
            if (nxt := entry.lifecycle.replaced_by) is not None:
                self.predecessors.setdefault(nxt, set()).add(entry.entry_id)
            for link in entry.links:
                if link.kind is LinkKind.CONTRADICTS:
                    # Whichever side holds the link (#1162 F5).
                    self.contradicts.setdefault(entry.entry_id, set()).add(link.to)
                    self.contradicts.setdefault(link.to, set()).add(entry.entry_id)

    def replaced(self, entry_id: str, by: str) -> None:
        """Record that ``entry_id`` was retired into ``by`` during this run."""
        self.predecessors.setdefault(by, set()).add(entry_id)

    def lineage(self, record_id: str) -> set[str]:
        """``record_id`` and every entry replaced, through a chain, by it."""
        seen = {record_id}
        stack = [record_id]
        while stack:
            for prev in self.predecessors.get(stack.pop(), ()):
                if prev not in seen:
                    seen.add(prev)
                    stack.append(prev)
        return seen


def _contradicting(entries: Entries, index: _Index, record_id: str) -> list[str]:
    """The active user entries joined by ``contradicts`` to ``record_id`` or a record it
    replaced, whichever side holds the link (#1162 F5), in id order."""
    record = entries[record_id]
    # Only the app's records are its lineage, never a user entry retired into it (#1168 F1).
    chain = {
        entry_id
        for entry_id in index.lineage(record_id)
        if (e := entries.get(entry_id)) is not None
        and e.origin is Origin.APP
        and e.source_app == record.source_app
    }
    found = {other for entry_id in chain for other in index.contradicts.get(entry_id, ())}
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
    them can have been stated anew, so no event scans every entry for its records (#1162 F6),
    and the entries are indexed once for all of them (#1170).
    """
    if actor.user or actor.core or actor.source_app is None:
        return []
    records = [
        entry_id
        for entry_id in changed
        if (entry := entries.get(entry_id)) is not None and _stated_now(entry, before, actor)
    ]
    if not records:
        return []
    index = _Index(entries)
    lines: list[str] = []
    for record_id in records:
        for entry_id in _contradicting(entries, index, record_id):
            try:
                give_way(entries, actor, entry_id, record_id)
            except NotAuthorized:
                continue  # stated after the record
            index.replaced(entry_id, record_id)
            lines.append(
                f"rule 19: {entry_id} gave way to {record_id}: "
                f"{actor.source_app} reported a change since"
            )
    return lines
