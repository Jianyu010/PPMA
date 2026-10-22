"""The owner's one-time ``until`` backfill for app episodes (#1148, decided 2026-10-22).

Episodes an app's events made before #1158 have no ``until``, and rule 10 lets only their app give
one, so no trim and no exit check could ever let them go: ~147k tokens of the owner's surface
stayed on every full-surface ask. The owner decided the Core gives each such episode one end,
once: ``first_seen + LIFETIME``, as a situation (never earlier than ``MIN_DELAY`` from now, so
nothing is overdue at once), through ``surface.primitives.owner_backfill_until``, the one
exemption from rule 10. Each entry is written with its ``until`` timer in one decision whose
basis names the migration. Only episodes first seen before ``CUTOFF`` qualify, and the marker
records the run. When its time comes, an episode gets the ordinary exit check.
"""

from datetime import UTC, datetime, timedelta

from ppma.core.decisions import Delta
from ppma.core.ingestor.proposal import UNTIL_KIND, until_timer_id, until_timer_key
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.surface.entry import Entries, Entry, Origin
from ppma.core.surface.primitives import Actor, owner_backfill_until
from ppma.storage.ports.read import StateReader

MIGRATION = "migrations/episode-until-v1"
"""Marker of a space whose app episodes were given their one ``until``."""

DECISION = "#1148"
"""Where the owner's decision is recorded."""

LIFETIME = timedelta(days=7)
"""An episode's end: seven days after it was first seen."""

CUTOFF = datetime(2026, 10, 23, tzinfo=UTC)
"""Only episodes first seen before this are backfilled: the ones made before #1158 told
jurisdiction to give every situation an ``until``. It keeps the backfill one-time by construction:
a later episode without an ``until`` is never given one by it."""

EXPIRES = CUTOFF + timedelta(days=38)
"""After this the migration does nothing at all, not even read: an install it found nothing in
never pays for it again (#1178 F2)."""

MIN_DELAY = timedelta(hours=1)
"""The earliest end the backfill gives, so no exit check fires at start."""

STAGGER = timedelta(minutes=1)
"""The gap between clamped ends: episodes already past their natural end leave one a minute,
in ``first_seen`` order, not all at ``now + MIN_DELAY`` (#1178 F1)."""

ACTOR = f"migration:{MIGRATION}"
"""The event ref of the migration's Core actor: the only actor the rule-10 exemption accepts."""


def due(entry: Entry, now: datetime, clamped: int = 0) -> datetime:
    """The ``until`` the backfill gives ``entry``: first seen + ``LIFETIME``, or, when that has
    already passed, ``now + MIN_DELAY`` plus ``clamped`` staggers (#1178 F1)."""
    natural = entry.times.first_seen + LIFETIME
    floor = now + MIN_DELAY
    return natural if natural >= floor else floor + clamped * STAGGER


def eligible(entry: Entry) -> bool:
    """An active app episode first seen before ``CUTOFF``, with no ``until`` and no holder."""
    return (
        entry.times.first_seen < CUTOFF
        and entry.active
        and entry.category == "episode"
        and entry.origin is Origin.APP
        and entry.until is None
        and entry.hold is None
    )


async def backfill(state: StateReader, space: str, entries: Entries, now: datetime) -> list[Delta]:
    """The deltas that give every eligible episode its ``until`` and arm its timer, then the
    marker; empty when the space already ran it or has nothing to backfill (so a restart of
    any other store commits nothing)."""
    if await state.get(space, MIGRATION) is not None:
        return []
    actor = Actor(event_id=ACTOR, at=now, source_app=None, user=False, core=True)
    working = dict(entries)
    deltas: list[Delta] = []
    clamped = 0
    for entry in sorted(working.values(), key=lambda e: (e.times.first_seen, e.entry_id)):
        if not eligible(entry):
            continue
        until = due(entry, now, clamped)
        if until > entry.times.first_seen + LIFETIME:
            clamped += 1
        changed = owner_backfill_until(working, actor, entry.entry_id, until, migration=ACTOR)
        deltas.append(Delta(key=entry_key(changed.entry_id), value=changed.model_dump(mode="json")))
        deltas.append(
            Delta(
                key=until_timer_key(changed.entry_id),
                value={
                    "timer_id": until_timer_id(changed.entry_id),
                    "due_at": until.isoformat(),
                    "status": "pending",
                    "payload": {"kind": UNTIL_KIND, "entry_id": changed.entry_id},
                },
            )
        )
    if not deltas:
        return []
    deltas.append(Delta(MIGRATION, {"complete": True, "episodes": len(deltas) // 2}))
    return deltas
