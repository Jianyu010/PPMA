"""Which side of a contradiction prevails (primitives rule 11, ADR-0025 Amendment 1, #1143).

An app's record stays until its app changes it (rule 10), so a contradicted record is not
removed: it is marked ``challenged`` with the entry that prevails, and every surface shows the
mark, so the Commander acts on the prevailing claim and uses the record only for the ids its app
knows it by. Only authoritative claims take part: the user's explicit correction (an entry a
``user.correction`` shaped) and apps' records. Of two such entries joined by an active
``contradicts`` link, the claim stated last prevails (``Times.stated_at``); at the same moment
the user's correction prevails over an app, and two apps leave the contradiction open. A user's
wish ("move it", a ``user.request``) and PPMA's own extractions and inferences mark nothing.

Derived from the entries, never stored, and pure: it imports only from the surface.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from ppma.core.surface.entry import Entry, JsonValue, LinkKind, Origin

CORRECTION_TYPE = "user.correction"
"""The event type of the user's explicit correction (``ppma_contracts.standard``)."""


@dataclass(frozen=True)
class Challenge:
    """The entry that prevails over a challenged one."""

    by: str
    origin: Origin
    source_app: str | None = None

    def rendered(self, entry: Entry) -> dict[str, JsonValue]:
        """The ``challenged`` block of ``entry``'s rendered line."""
        who = "the user's correction" if self.origin is Origin.USER else f"{self.source_app}'s"
        note = f"{self.by} ({who}) is newer and prevails: act on it as the truth"
        if entry.origin is Origin.APP:
            note += (
                f"; this record still holds {entry.source_app}'s ids: use them to command "
                f"{entry.source_app} to bring it in line"
            )
        return {"by": self.by, "note": note}


def _authoritative(entry: Entry) -> bool:
    if not entry.active:
        return False
    if entry.origin is Origin.APP:
        return True
    return entry.origin is Origin.USER and any(
        source.type == CORRECTION_TYPE for source in entry.shaped_by or ()
    )


def _rank(entry: Entry) -> tuple[object, int]:
    """Later claims first; at the same moment the user's correction over an app."""
    return (entry.times.stated_at, 1 if entry.origin is Origin.USER else 0)


def challenges(entries: Iterable[Entry]) -> dict[str, Challenge]:
    """Each challenged entry's id with the entry that prevails over it."""
    held = {entry.entry_id: entry for entry in entries if _authoritative(entry)}
    peers: dict[str, set[str]] = {}
    for entry in held.values():
        for link in entry.links:
            if link.kind is LinkKind.CONTRADICTS and link.to in held and link.to != entry.entry_id:
                peers.setdefault(entry.entry_id, set()).add(link.to)
                peers.setdefault(link.to, set()).add(entry.entry_id)
    marks: dict[str, Challenge] = {}
    for entry_id, ids in peers.items():
        entry = held[entry_id]
        best = max((held[peer] for peer in sorted(ids)), key=_rank)
        if _rank(best) > _rank(entry):
            marks[entry_id] = Challenge(best.entry_id, best.origin, best.source_app)
    return marks
