"""Shared builders for surface tests: deterministic ids, actors and entries."""

import itertools
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue, Link, Origin, Tier
from ppma.core.surface.primitives import Actor, create_entry

T0 = datetime(2026, 10, 13, 6, 0, tzinfo=UTC)


def counter_ids(prefix: str = "e") -> Callable[[], str]:
    """A deterministic id factory: ``e0001``, ``e0002``, ..."""
    n = itertools.count(1)
    return lambda: f"{prefix}{next(n):04d}"


def at(hours: float = 0.0) -> datetime:
    """``T0`` plus ``hours``."""
    return T0 + timedelta(hours=hours)


def app_actor(app: str = "health", *, event_id: str = "ev1", when: datetime = T0) -> Actor:
    """An app's event."""
    return Actor(event_id=event_id, at=when, source_app=app, user=False)


def user_actor(*, event_id: str = "u1", when: datetime = T0) -> Actor:
    """A ``user.*`` event."""
    return Actor(event_id=event_id, at=when, source_app=None, user=True)


def core_actor(*, event_id: str = "t1", when: datetime = T0) -> Actor:
    """PPMA itself (a timer, a trim): no app, not the user, ``core=True``."""
    return Actor(event_id=event_id, at=when, source_app=None, user=False, core=True)


def add(
    entries: Entries,
    actor: Actor,
    *,
    entry_id: str = "x1",
    category: str = "fact",
    text: str = "Weight 78.4 kg",
    data: Mapping[str, JsonValue] | None = None,
    confidence: float = 0.8,
    tier: Tier = Tier.SITUATION,
    until: datetime | None = None,
    origin: Origin = Origin.INFERRED,
    source_app: str | None = None,
    links: tuple[Link, ...] = (),
) -> Entry:
    """Create an entry through the primitive with sensible defaults."""
    return create_entry(
        entries,
        actor,
        entry_id=entry_id,
        category=category,
        claim=Claim(text=text, data=dict(data or {})),
        confidence=confidence,
        tier=tier,
        until=until,
        origin=origin,
        source_app=source_app,
        links=links,
    )


def app_entry(entries: Entries, app: str = "health", *, entry_id: str = "g1") -> Entry:
    """An app's own record (origin app), as its event creates it."""
    return add(
        entries,
        app_actor(app),
        entry_id=entry_id,
        category="goal",
        text="70 kg by Dec 31",
        tier=Tier.PROFILE,
        origin=Origin.APP,
        source_app=app,
    )


def user_entry(entries: Entries, *, entry_id: str = "u1") -> Entry:
    """What the user stated (origin user)."""
    return add(
        entries,
        user_actor(),
        entry_id=entry_id,
        category="preference",
        text="Prefers morning runs",
        tier=Tier.PROFILE,
        origin=Origin.USER,
    )
