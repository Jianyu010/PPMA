"""Rule 19: an app's changed report takes back what the user said against it (#1143).

The user's correction of an app's record, or a wish to change what the app holds, stands beside
the record, linked ``contradicts`` (rule 10; ``challenges`` marks the record while the user's
claim is the newer one). When that app later states the record anew (a changed claim, or a new
record that replaced it), the app has reported a change since: the user's entry gives way to it
(primitives rule 11, ``give_way``), deterministically, whatever the model answered. An app that
restates the record unchanged adds evidence only, so the user's correction keeps prevailing.
"""

from collections.abc import Mapping

from ppma.core.surface.entry import Entries, Entry, LinkKind, Origin
from ppma.core.surface.primitives import Actor, NotAuthorized, give_way


def _stated_now(entry: Entry, before: Mapping[str, Entry], actor: Actor) -> bool:
    """Whether ``actor``'s event stated ``entry``, an app's record, anew."""
    if not entry.active or entry.origin is not Origin.APP or entry.source_app != actor.source_app:
        return False
    old = before.get(entry.entry_id)
    return entry.times.stated == actor.at and (old is None or old.claim != entry.claim)


def yield_to_app(entries: Entries, before: Mapping[str, Entry], actor: Actor) -> list[str]:
    """Rule 19 for one app event; rationale lines (none when nothing gave way)."""
    if actor.user or actor.core or actor.source_app is None:
        return []
    records = [entry.entry_id for entry in entries.values() if _stated_now(entry, before, actor)]
    lines: list[str] = []
    for record_id in records:
        for entry in list(entries.values()):
            if not (
                entry.active
                and entry.origin is Origin.USER
                and any(link.kind is LinkKind.CONTRADICTS for link in entry.links)
            ):
                continue
            try:
                give_way(entries, actor, entry.entry_id, record_id)
            except NotAuthorized:
                continue  # it does not contradict this record, or was stated after it
            lines.append(
                f"rule 19: {entry.entry_id} gave way to {record_id}: "
                f"{actor.source_app} reported a change since"
            )
    return lines
