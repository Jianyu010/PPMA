"""The nine primitives: the only way an entry changes, and the only memory rules (spec §7.1).

Each primitive works on a working copy of a space's entries, mutates it in place and returns the
new entry. They know nothing about verbs, models or storage. The rules they enforce hold whatever
a model answered, because ``origin`` and ``source_app`` come from the ``Actor`` the Core derived
from the event, never from a model's arguments (spec §14 rules 4-6; plan §4.2 rules 1-7):

1. ids must exist; a retired entry cannot be changed, only linked to or replaced;
2. ``origin``/``source_app`` are consistent with the actor (``derive_origin``);
3. USER and APP entries have confidence 1 whatever was asked;
4. an APP entry's claim and confidence change only by that app or the user; a USER entry's only
   by the user (it gives way to an app's newer record only by rule 11); the Core actor
   (``core=True``: an ``until`` timer, a trimming pass) may retire a situation with a reason and
   move its ``until`` whatever its origin, because letting go retires attention, not truth
   (spec §9, plan §12 deviation 2); links and evidence may be added by anyone;
5. ``until`` only on situations; confidence in [0, 1];
6. a link's target must exist and a link is never duplicated;
7. every change stamps ``times.last_changed``; evidence stamps ``times.last_seen``;
8. a holder record (ADR-0039) is set only by the Core actor or by the app whose own record the
   entry is, never through a verb (``set_holder`` is not a verb primitive);
9. an entry that carries a holder record keeps its claim, tier and ``until`` and stays active
   until its own app changes them (a ``closed`` report retires it): the user, another app and
   the Core actor (a let-go, a trim) may only add evidence and links (#792), and no new entry
   (nor an existing one, rewritten) may name the same ``work``. So the model's verbs reinforce
   held work but never supersede, replace, retire or duplicate it, and the hold never strays
   from the work it names.
10. an APP entry states what its app holds, so it stays active until that app changes it
   (#1122): neither the user nor another app retires it, and the Core actor retires it only
   once its ``until`` has passed (a let-go, a trim letting go of what has run its course),
   never earlier; only its app gives it an ``until`` or brings it forward. The user's wish
   to change what the app holds is a request for a command, not a retirement of the app's fact.
11. a claim is ``stated`` when it is made or changed to something else, never when it is seen
   again (#1143): of a contradiction between the user's explicit correction and an app's record,
   or two apps' records, the claim stated last prevails (``challenges``). A user's entry that
   contradicts an app's record gives way (``give_way``) only to that app, once the app states its
   record anew after the user's entry was stated: the app reported a change since.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from ppma.core.surface.entry import (
    Claim,
    Entries,
    Entry,
    EventSource,
    Evidence,
    Hold,
    Lifecycle,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)


@dataclass(frozen=True)
class Actor:
    """Who is acting, derived from the event by the Core, never from a model answer.

    ``core=True`` is the Core acting on its own (an ``until`` timer, a trimming pass): no app, not
    the user, and ``event_id`` is the trigger ref (``"timer:<id>"``, the surface_oversize message
    id).
    """

    event_id: str
    at: datetime
    source_app: str | None
    user: bool
    core: bool = False
    sources: tuple[EventSource, ...] = ()
    """The events whose information this actor's changes carry (flow policy, ADR-0033): the
    event itself, a batch's events, the surfaces a trimming pass saw, a dispatch's sources."""

    def __post_init__(self) -> None:
        if self.core and (self.user or self.source_app is not None):
            raise ValueError("the Core actor is neither the user nor an app")


class SurfaceError(Exception):
    """A primitive refused; the verb application that caused it is dropped as a whole."""


class UnknownEntry(SurfaceError):
    """An entry id that does not exist."""


class RetiredEntry(SurfaceError):
    """A retired entry cannot be changed (only linked to or replaced by a new one)."""


class NotAuthorized(SurfaceError):
    """The actor may not change this entry, or claimed an origin it does not have."""


class InvalidValue(SurfaceError):
    """A value outside the rules: confidence out of range, ``until`` on a profile entry, ..."""


def derive_origin(actor: Actor, *, from_record: bool, asserted: bool) -> tuple[Origin, str | None]:
    """The origin an entry gets from the actor that creates it (rule 2).

    No record (jurisdiction made it up) → INFERRED; a record from a ``user.*`` event → USER; a
    record the app asserted about its own event → APP with the app; any other record → EXTRACTED.
    The Core actor vouches for nothing but its own inference: always INFERRED.
    """
    if not from_record or actor.core:
        return Origin.INFERRED, None
    if actor.user:
        return Origin.USER, None
    if asserted and actor.source_app is not None:
        return Origin.APP, actor.source_app
    return Origin.EXTRACTED, None


def _get(entries: Entries, entry_id: str) -> Entry:
    try:
        return entries[entry_id]
    except KeyError:
        raise UnknownEntry(f"unknown entry {entry_id!r}") from None


def _changeable(entries: Entries, entry_id: str) -> Entry:
    entry = _get(entries, entry_id)
    if not entry.active:
        raise RetiredEntry(f"entry {entry_id!r} is retired")
    return entry


def _authorized(entry: Entry, actor: Actor, *, attention: bool = False) -> None:
    """Rule 4: the protected fields of USER and APP entries.

    ``attention`` marks the two changes that retire or extend attention rather than truth
    (``retire``, ``set_until``): on a situation they are open to the Core actor whatever the
    entry's origin.
    """
    if actor.user:
        return
    if attention and actor.core and entry.tier is Tier.SITUATION:
        return
    if entry.origin is Origin.USER:
        raise NotAuthorized(f"entry {entry.entry_id!r} was stated by the user")
    if entry.origin is Origin.APP and actor.source_app != entry.source_app:
        raise NotAuthorized(
            f"entry {entry.entry_id!r} is {entry.source_app!r}'s own record, "
            f"not {actor.source_app!r}'s"
        )


def _not_held(entry: Entry, actor: Actor) -> None:
    """Rule 9: held work changes only by its own app."""
    if entry.hold is None:
        return
    own_app = actor.source_app is not None and actor.source_app == entry.source_app
    if own_app and not actor.user and not actor.core:
        return
    raise NotAuthorized(
        f"entry {entry.entry_id!r} carries who holds {entry.hold.work}: it changes only by "
        f"{entry.source_app!r} (it ends when the work is closed there)"
    )


def _own_app(entry: Entry, actor: Actor) -> bool:
    """Whether ``actor`` is the app whose own record ``entry`` is."""
    if actor.user or actor.core or actor.source_app is None:
        return False
    return actor.source_app == entry.source_app


def _app_record_stands(entry: Entry, actor: Actor) -> None:
    """Rule 10: an APP entry is retired by its own app, or by the Core once its time is past."""
    if entry.origin is not Origin.APP or _own_app(entry, actor):
        return
    if actor.core and entry.until is not None and entry.until <= actor.at:
        return
    raise NotAuthorized(
        f"entry {entry.entry_id!r} states what {entry.source_app!r} holds: it stays until "
        f"{entry.source_app!r} reports a change"
        + (" or its until has passed" if actor.core else "")
    )


def _fold(value: object) -> str | None:
    """A work URI as identity compares it (``identity._normalise``), or None."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split()).casefold() or None


def _not_held_work(entries: Entries, claim: Claim, *, other_than: str | None = None) -> None:
    """Rule 9: no other entry may name work an entry already holds (one entry per held work)."""
    work = _fold(claim.data.get("work"))
    if work is None:
        return
    for entry in entries.values():
        if entry.entry_id == other_than:
            continue
        if entry.active and entry.hold is not None and _fold(entry.hold.work) == work:
            raise NotAuthorized(
                f"{entry.hold.work} is held on entry {entry.entry_id!r}: reinforce it instead"
            )


def _check_origin(actor: Actor, origin: Origin, source_app: str | None) -> None:
    """Rule 2: an origin is only what the actor can vouch for."""
    if origin is Origin.USER and not actor.user:
        raise NotAuthorized("only a user event creates a user entry")
    if origin is Origin.APP and (
        actor.user or source_app is None or source_app != actor.source_app
    ):
        raise NotAuthorized(f"only {source_app!r}'s own event creates its app entry")
    if origin is not Origin.APP and source_app is not None:
        raise InvalidValue("source_app is set only on an app entry")


def _check_confidence(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise InvalidValue(f"confidence must be a number in [0, 1], not {value!r}")
    if not 0.0 <= value <= 1.0:
        raise InvalidValue(f"confidence {value!r} is outside [0, 1]")
    return float(value)


def _check_until(tier: Tier, until: datetime | None) -> None:
    if until is not None and tier is not Tier.SITUATION:
        raise InvalidValue("until is set only on a situation")


def shaped(entry: Entry, actor: Actor) -> tuple[EventSource, ...] | None:
    """``entry.shaped_by`` plus the actor's sources; an unknown record stays unknown."""
    if entry.shaped_by is None:
        return None
    return tuple(dict.fromkeys((*entry.shaped_by, *actor.sources)))


def _put(entries: Entries, entry: Entry) -> Entry:
    entries[entry.entry_id] = entry
    return entry


def _changed(entries: Entries, entry: Entry, actor: Actor, **update: object) -> Entry:
    """Rule 7: write the update and stamp ``last_changed``."""
    times = entry.times.model_copy(update={"last_changed": actor.at})
    changed = {**update, "times": times, "shaped_by": shaped(entry, actor)}
    return _put(entries, entry.model_copy(update=changed))


def create_entry(
    entries: Entries,
    actor: Actor,
    *,
    entry_id: str,
    category: str,
    claim: Claim,
    confidence: float,
    tier: Tier,
    until: datetime | None,
    origin: Origin,
    source_app: str | None,
    links: Iterable[Link] = (),
    tier_reason: str | None = None,
) -> Entry:
    """Create an entry; ``origin``/``source_app`` must be what ``derive_origin`` gave."""
    if entry_id in entries:
        raise InvalidValue(f"entry {entry_id!r} already exists")
    if not category:
        raise InvalidValue("category is required")
    _check_origin(actor, origin, source_app)
    _not_held_work(entries, claim)
    value = _check_confidence(confidence)
    _check_until(tier, until)
    kept: list[Link] = []
    for link in links:
        if link.to == entry_id:
            raise InvalidValue("an entry cannot link to itself")
        _get(entries, link.to)
        if link not in kept:
            kept.append(link)
    fixed = 1.0 if origin in (Origin.USER, Origin.APP) else value
    times = Times(first_seen=actor.at, last_seen=actor.at, last_changed=actor.at, stated=actor.at)
    entry = Entry(
        entry_id=entry_id,
        category=category,
        claim=claim,
        origin=origin,
        source_app=source_app,
        confidence=fixed,
        tier=tier,
        tier_reason=tier_reason,
        until=until,
        links=tuple(kept),
        times=times,
        shaped_by=tuple(dict.fromkeys(actor.sources)),
    )
    return _put(entries, entry)


def set_claim(entries: Entries, actor: Actor, entry_id: str, claim: Claim) -> Entry:
    """Overwrite the claim in place (the entry's value changed)."""
    entry = _changeable(entries, entry_id)
    _authorized(entry, actor)
    _not_held(entry, actor)
    if entry.hold is not None and _fold(claim.data.get("work")) != _fold(entry.hold.work):
        # the work URI is the held entry's identity: its own app may retitle it, never move it
        raise InvalidValue(f"entry {entry_id!r} holds {entry.hold.work}; its work cannot change")
    _not_held_work(entries, claim, other_than=entry_id)
    changed = _changed(entries, entry, actor, claim=claim)
    if claim == entry.claim:
        return changed
    times = changed.times.model_copy(update={"stated": actor.at})  # rule 11: a new claim
    return _put(entries, changed.model_copy(update={"times": times}))


def set_confidence(entries: Entries, actor: Actor, entry_id: str, value: float) -> Entry:
    """Set the confidence; a USER or APP entry stays at 1 whatever was asked (rule 3)."""
    entry = _changeable(entries, entry_id)
    _authorized(entry, actor)
    checked = _check_confidence(value)
    fixed = 1.0 if entry.origin in (Origin.USER, Origin.APP) else checked
    return _changed(entries, entry, actor, confidence=fixed)


def set_tier(
    entries: Entries, actor: Actor, entry_id: str, tier: Tier, reason: str | None
) -> Entry:
    """Move the entry between profile and situation; moving to profile drops its ``until``.

    A move to a situation keeps both the end and its mark: the entry is still open, so an end
    the Core defaulted still is the Core's own horizon, not one the user stated (#1279 review F6).
    """
    entry = _changeable(entries, entry_id)
    _not_held(entry, actor)
    stays = tier is Tier.SITUATION
    until = entry.until if stays else None
    return _changed(
        entries,
        entry,
        actor,
        tier=tier,
        tier_reason=reason,
        until=until,
        until_default=entry.until_default if stays else False,
    )


def set_until(
    entries: Entries, actor: Actor, entry_id: str, until: datetime | None, *, default: bool = False
) -> Entry:
    """Set when a situation is expected to stop mattering (rule 5: situations only).

    ``default`` marks the Core's own attention default rather than an end someone stated, which
    rule 16 never reads as a deadline. A set without it clears the mark.
    """
    entry = _changeable(entries, entry_id)
    _authorized(entry, actor, attention=True)
    _not_held(entry, actor)
    _check_until(entry.tier, until)
    if (
        entry.origin is Origin.APP
        and not _own_app(entry, actor)
        and until is not None
        and (entry.until is None or until <= actor.at or until < entry.until)
    ):
        # Rule 10: only its app gives its record an end or brings it forward, so none lets it
        # go early.
        raise NotAuthorized(
            f"entry {entry.entry_id!r} is {entry.source_app!r}'s own record: only "
            f"{entry.source_app!r} may give it an until or bring its until forward"
        )
    return _changed(entries, entry, actor, until=until, until_default=default)


BACKFILL_ACTOR = "migration:migrations/episode-until-v1"
"""The one actor ref ``owner_backfill_until`` accepts: the startup migration's Core actor (#1148).
Fixed here, not passed in, so no other caller can claim the exemption (#1184 F3)."""


def owner_backfill_until(entries: Entries, actor: Actor, entry_id: str, until: datetime) -> Entry:
    """The owner's one-time exemption from rule 10 (#1148, decided 2026-10-22): give an app's
    ``episode`` that has no ``until`` one, as a situation, so it can leave the surfaces.

    Rule 10 (``set_until``) lets only an app give its own record an end. Episodes made before
    jurisdiction was told to give every situation an ``until`` (#1158) never got one, so nothing
    could let them go. The owner decided that the Core gives those existing episodes one end, once.
    Only the startup migration ``core.facade.episode_until`` calls this. It acts as the Core and
    touches only an active app episode with no ``until`` that nobody holds, and only for an end
    still ahead; anything else stays under rule 10. The actor must be the migration's own
    ref (``BACKFILL_ACTOR``), which ``actor`` must carry (#1178 F3, #1184 F3).
    """
    entry = _changeable(entries, entry_id)
    if not actor.core or actor.event_id != BACKFILL_ACTOR:
        raise NotAuthorized("only the Core's one-time migration backfills an until")
    if until <= actor.at:
        raise InvalidValue("the backfilled until must be ahead: it may not let an app record go")
    if entry.category != "episode" or entry.origin is not Origin.APP or entry.until is not None:
        raise InvalidValue(f"entry {entry_id!r} is not an app episode without an until")
    _not_held(entry, actor)
    _check_until(Tier.SITUATION, until)
    return _changed(entries, entry, actor, tier=Tier.SITUATION, until=until)


def add_evidence(entries: Entries, actor: Actor, entry_id: str, summary: str) -> Entry:
    """Attach the actor's event as evidence and stamp ``last_seen`` (anyone may)."""
    entry = _changeable(entries, entry_id)
    evidence = Evidence(event_id=actor.event_id, at=actor.at, summary=summary)
    times = entry.times.model_copy(update={"last_seen": actor.at})
    update = {
        "evidence": (*entry.evidence, evidence),
        "evidence_count": entry.evidence_count + 1,
        "times": times,
    }
    return _put(entries, entry.model_copy(update={**update, "shaped_by": shaped(entry, actor)}))


def add_link(entries: Entries, actor: Actor, entry_id: str, kind: LinkKind, to: str) -> Entry:
    """Add ``kind -> to`` once (rule 6: ``to`` must exist, may be retired; no duplicates)."""
    entry = _changeable(entries, entry_id)
    if to == entry_id:
        raise InvalidValue("an entry cannot link to itself")
    _get(entries, to)
    if entry.has_link(kind, to):
        return entry
    return _changed(entries, entry, actor, links=(*entry.links, Link(kind=kind, to=to)))


def remove_link(entries: Entries, actor: Actor, entry_id: str, kind: LinkKind, to: str) -> Entry:
    """Remove ``kind -> to`` if present; a missing link is not a change."""
    entry = _changeable(entries, entry_id)
    if not entry.has_link(kind, to):
        return entry
    links = tuple(link for link in entry.links if not (link.kind is kind and link.to == to))
    return _changed(entries, entry, actor, links=links)


def retire(
    entries: Entries,
    actor: Actor,
    entry_id: str,
    reason: str,
    replaced_by: str | None = None,
) -> Entry:
    """Retire the entry with its reason and, when superseded, its successor (which must exist).

    The Core actor retires only with a reason: a let-go or a trim must say why (rule 4).
    """
    entry = _changeable(entries, entry_id)
    if actor.core and not reason.strip():
        raise InvalidValue("the Core retires an entry only with a reason")
    _authorized(entry, actor, attention=True)
    _not_held(entry, actor)
    _app_record_stands(entry, actor)
    if replaced_by is not None:
        if replaced_by == entry_id:
            raise InvalidValue("an entry cannot replace itself")
        _get(entries, replaced_by)
    lifecycle = Lifecycle(state="retired", replaced_by=replaced_by, reason=reason)
    return _changed(entries, entry, actor, lifecycle=lifecycle)


APP_CHANGED = "its app reported a change since"
"""Why a user's entry gave way to the app's record it contradicted (rule 11)."""


def give_way(entries: Entries, actor: Actor, entry_id: str, record_id: str) -> Entry:
    """Rule 11: retire the user's ``entry_id``, replaced by ``record_id``, the app's record it
    contradicts (or the one that replaced it), once that app stated the record anew after it."""
    entry = _changeable(entries, entry_id)
    record = _changeable(entries, record_id)
    if entry.origin is not Origin.USER or record.origin is not Origin.APP:
        raise NotAuthorized(f"{entry_id!r} gives way only as a user's entry to an app's record")
    if not _own_app(record, actor):
        raise NotAuthorized(f"only {record.source_app!r} makes {entry_id!r} give way")
    if not _contradicts(entries, entry, record):
        raise NotAuthorized(f"{entry_id!r} does not contradict {record_id!r}")
    if record.times.stated_at <= entry.times.stated_at:
        raise NotAuthorized(f"{record_id!r} was not stated after {entry_id!r}")
    lifecycle = Lifecycle(state="retired", replaced_by=record_id, reason=APP_CHANGED)
    return _changed(entries, entry, actor, lifecycle=lifecycle)


def _contradicts(entries: Entries, entry: Entry, record: Entry) -> bool:
    """Whether ``entry`` and ``record`` (or a record of its app it replaced) are joined by
    ``contradicts``, whichever side holds the link (as ``challenges`` reads it, #1162).

    Only the app's records are its lineage: a user entry retired into it (a correction that
    already gave way) is not, nor is what that entry contradicted (#1168 review F1).
    """

    def lineage(other: Entry | None) -> bool:
        return (
            other is not None
            and other.origin is Origin.APP
            and other.source_app == record.source_app
            and _leads_to(entries, other.entry_id, record.entry_id)
        )

    if any(
        link.kind is LinkKind.CONTRADICTS and lineage(entries.get(link.to)) for link in entry.links
    ):
        return True
    return any(
        other.has_link(LinkKind.CONTRADICTS, entry.entry_id) and lineage(other)
        for other in entries.values()
    )


def _leads_to(entries: Entries, start: str, target: str) -> bool:
    """Whether ``start`` is ``target`` or was replaced, through a chain, by it."""
    seen: set[str] = set()
    current: str | None = start
    while current is not None and current not in seen:
        if current == target:
            return True
        seen.add(current)
        found = entries.get(current)
        current = None if found is None else found.lifecycle.replaced_by
    return False


def set_holder(entries: Entries, actor: Actor, entry_id: str, hold: Hold | None) -> Entry:
    """Set who holds the work an app entry names (rule 8): the Core, or the entry's own app."""
    entry = _changeable(entries, entry_id)
    own_app = (
        not actor.user
        and entry.origin is Origin.APP
        and actor.source_app is not None
        and actor.source_app == entry.source_app
    )
    if not (actor.core or own_app):
        raise NotAuthorized(f"only the Core or {entry.source_app!r} sets who holds {entry_id!r}")
    if entry.hold == hold:
        return entry
    return _changed(entries, entry, actor, hold=hold)
