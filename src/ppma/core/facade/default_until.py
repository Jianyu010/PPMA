"""The one-time ``until`` backfill for situations the Core's default never reached (#1279).

An ``until`` the Core sets itself is attention, not a date someone stated (rule 4), and rule 16
reads an entry's ``until`` as a deadline: a commitment whose end the Core wrote would look like it
ends before its plan does. So the Core marks its own default ``until_default``, and rule 16 never
reads that mark (#1279 review F2). The pass that sets the default only covers what a model's answer
created or changed after #1279 lands, so situations already open on the owner's install would stay
off the exit check until the model next touched them. The owner's decision (#1279) is that they get
the same default once, at start, through ``surface.primitives.set_until`` as the Core. It moves no
``last_changed``: the end is the Core's attention, not a change to what the entry claims, so rule 16
never reads the backfill as an edit made after the plan (#1279 review F5).

Each entry is written with its ``until`` timer in one decision whose basis names the migration.
Only situations no app owns qualify: rule 10 keeps an app's record for its app. The end is
``now + DEFAULT_SITUATION_TTL``, staggered a minute apart in ``first_seen`` order, so a start
commit does not put them all on the exit check at one instant.
"""

from datetime import datetime, timedelta

from ppma.core.decisions import Delta
from ppma.core.ingestor.applying import DEFAULT_SITUATION_TTL
from ppma.core.ingestor.proposal import UNTIL_KIND, until_timer_id, until_timer_key
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.surface.entry import Entries, Entry, Origin, Tier
from ppma.core.surface.primitives import Actor, SurfaceError, set_until
from ppma.storage.ports.read import StateReader

MIGRATION = "migrations/default-until-v1"
"""Marker of a space whose open situations were given the Core's default end."""

DECISION = "#1279"
"""Where the owner's decision is recorded."""

STAGGER = timedelta(minutes=1)
"""The gap between the backfilled ends, so the exit check sees them one at a time."""

ACTOR = f"migration:{MIGRATION}"
"""The event ref of the migration's Core actor."""


def eligible(entry: Entry) -> bool:
    """An active situation with no ``until`` that no app's rule 10 keeps, and no holder."""
    return (
        entry.active
        and entry.tier is Tier.SITUATION
        and entry.until is None
        and entry.origin is not Origin.APP
        and entry.hold is None
    )


async def backfill(state: StateReader, space: str, entries: Entries, now: datetime) -> list[Delta]:
    """The deltas that give every eligible situation the Core's default ``until`` and arm its
    timer, then the marker; empty when the space already ran it or has nothing to backfill (so a
    restart of any other store commits nothing)."""
    if await state.get(space, MIGRATION) is not None:
        return []
    actor = Actor(event_id=ACTOR, at=now, source_app=None, user=False, core=True)
    working = dict(entries)
    deltas: list[Delta] = []
    landed = 0
    for entry in sorted(working.values(), key=lambda e: (e.times.first_seen, e.entry_id)):
        if not eligible(entry):
            continue
        until = now + DEFAULT_SITUATION_TTL + landed * STAGGER
        try:
            changed = set_until(working, actor, entry.entry_id, until, default=True)
        except SurfaceError:
            continue
        landed += 1
        # The end is the Core's own attention, not a change to what the entry claims: keep the
        # entry's own times, since the ``last_changed`` ``set_until`` stamps would read to rule 16
        # as a change after the plan and report a stale gap at upgrade (#1279 review F5).
        own = changed.model_copy(update={"times": entry.times})
        deltas.append(Delta(key=entry_key(own.entry_id), value=own.model_dump(mode="json")))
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
    deltas.append(Delta(MIGRATION, {"complete": True, "situations": landed}))
    return deltas
