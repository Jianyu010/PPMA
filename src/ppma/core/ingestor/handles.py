"""Attaching each app's handle to the entry its report landed on (ADR-0046 points 2 to 4).

An app event whose payload names an item (``id``) gives a handle for ``(app, id)``: its
changeability from the payload (``writable``, else ``ppma``, as ``core.changeability`` reads it),
its container from ``calendar`` or ``list``. After the verbs, the Core puts it on the entry the
event's record landed on in this run: a new entry (``own``), the entry the identity redirect
chose (``identity``), the entry a model's applied verb bound the record to (``model``) or the one
rule 20 made or found (``rule-20``). Of several such entries, the one naming the item wins; with
none naming it and more than one candidate, nothing is attached and the rationale says so. One
handle is on one entry: placing it takes it off any other. A removal report drops the app's
handle from the entry holding it; the entry retires only as rule 10 allows. Typed facts only,
never model text.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.core.ingestor.changeability import unstamp_shared
from ppma.core.surface.entry import Entries, Entry, Handle, HandleBy
from ppma.core.surface.handles import (
    CONTAINER_KINDS,
    find_holder,
    item_key,
    place_handle,
    without_handle,
)
from ppma.core.surface.verb_types import Applied
from ppma_contracts.envelope import Message

PPMA_APP = "ppma"
REMOVED_SUFFIXES = ("_removed", "_deleted")
"""An event type ending so reports the item gone from its app (``eventkit.event_removed``)."""
IDENTITY_REASON = "by identity ("
"""What the #389 redirect writes on a reinforce it made (``applying``)."""
RULE_20_REASON = "rule 20:"


@dataclass(frozen=True)
class Item:
    """The item an app event names, as typed payload facts."""

    app: str
    item_id: str
    changeable: bool | None
    container: str | None
    kind: str | None


def item_of(message: Message) -> Item | None:
    """The item an app event's payload names, else ``None`` (user and PPMA events never do)."""
    app = message.source.app
    if message.type.startswith("user.") or app == PPMA_APP:
        return None
    payload = message.payload
    item_id = payload.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    changeable = payload.get("writable")
    if not isinstance(changeable, bool):
        changeable = payload.get("ppma")
    container: str | None = None
    kind: str | None = None
    for field in CONTAINER_KINDS:
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            container, kind = value.strip(), field
            break
    return Item(
        app=app,
        item_id=item_id.strip(),
        changeable=changeable if isinstance(changeable, bool) else None,
        container=container,
        kind=kind,
    )


def is_removal(message: Message) -> bool:
    """Whether the event reports its item gone from its app."""
    return message.type.endswith(REMOVED_SUFFIXES) or message.payload.get("gone") is True


def _names(entry: Entry, item_id: str) -> bool:
    key = item_key(item_id)
    return any(
        isinstance(value, str) and item_key(value) == key
        for field, value in entry.claim.data.items()
        if field in ("id", "work")
    )


def _by(entry_id: str, before: Collection[str], applied: Sequence[Applied]) -> HandleBy:
    for result in applied:
        if entry_id not in (*result.created, *result.changed):
            continue
        if RULE_20_REASON in result.reason:
            return "rule-20"
        if IDENTITY_REASON in result.reason:
            return "identity"
    return "own" if entry_id not in before else "model"


def attach_handles(
    entries: Entries,
    events: Sequence[Message],
    before: Collection[str],
    applied: Sequence[Applied],
    *,
    now: datetime,
) -> list[str]:
    """Put each app event's handle on the entry its record landed on; one note per change."""
    notes: list[str] = []
    for message in events:
        item = item_of(message)
        if item is None:
            continue
        if is_removal(message):
            holder = find_holder(entries.values(), item.app, item.item_id)
            if holder is not None:
                entries[holder.entry_id] = without_handle(holder, item.app, item.item_id)
                notes.append(f"handle: {item.app} {item.item_id} gone from {holder.entry_id}")
            continue
        candidates = [
            entry_id
            for entry_id, entry in sorted(entries.items())
            if entry.active and any(replica.event_id == message.id for replica in entry.evidence)
        ]
        naming = [entry_id for entry_id in candidates if _names(entries[entry_id], item.item_id)]
        targets = naming or candidates
        if not targets:
            continue
        if len(targets) > 1:
            listed = ", ".join(targets)
            notes.append(f"handle: {item.app} {item.item_id} not attached: it shaped {listed}")
            continue
        entry_id = targets[0]
        handle = Handle(
            app=item.app,
            item_id=item.item_id,
            container=item.container,
            kind=item.kind,
            changeable=item.changeable,
            event_id=message.id,
            seen_at=now,
            by=_by(entry_id, before, applied),
        )
        had = entries[entry_id].handles
        moved = place_handle(entries, entry_id, handle)
        if moved is not None:
            notes.append(f"handle: {item.app} {item.item_id} moved from {moved} to {entry_id}")
        elif not any(old.app == item.app for old in had):
            notes.append(f"handle: {item.app} {item.item_id} on {entry_id} ({handle.by})")
        if unstamp_shared(entries, entry_id):
            notes.append(f"changeable: {entry_id} may be changed through another app")
    return notes
