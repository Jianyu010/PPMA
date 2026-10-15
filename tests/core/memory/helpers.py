"""Shared builders for memory-kernel tests: deterministic ids, observations, hubs."""

import itertools
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Literal

from ppma.core.memory import Claim, Observation, Observe, Provenance, SourceRef
from ppma.core.memory.types import JsonValue, Origin

T0 = datetime(2026, 10, 13, 6, 0, tzinfo=UTC)
SourceKind = Literal["event", "outcome", "timer", "dispatch", "user"]


def counter_ids(prefix: str = "i") -> Callable[[], str]:
    """A deterministic id factory: ``i0001``, ``i0002``, ..."""
    n = itertools.count(1)
    return lambda: f"{prefix}{next(n):04d}"


def at(hours: float = 0.0, *, base: datetime = T0) -> datetime:
    """``T0`` plus ``hours`` (the demo clock shape)."""
    return base + timedelta(hours=hours)


def source(app: str = "health", event_id: str = "e1", kind: SourceKind = "event") -> SourceRef:
    return SourceRef(app=app, event_id=event_id, kind=kind)


def claim(data: Mapping[str, JsonValue], text: str = "rendered") -> Claim:
    return Claim(text=text, data=data)


def prov(when: datetime = T0, *, trigger: str = "test") -> Provenance:
    return Provenance(at=when, trigger=trigger)


def observation(
    category: str,
    data: Mapping[str, JsonValue],
    *,
    text: str = "rendered",
    app: str = "health",
    event_id: str = "e1",
    origin: Origin = Origin.APP_FACT,
    assertion: bool = False,
    request: bool = False,
    when: datetime = T0,
    confidence: float = 0.8,
) -> Observation:
    return Observation(
        category=category,
        claim=claim(data, text),
        source=source(app, event_id),
        observed_at=when,
        origin=origin,
        confidence=confidence,
        assertion=assertion,
        request=request,
    )


def observe_op(
    category: str,
    data: Mapping[str, JsonValue],
    *,
    text: str = "rendered",
    app: str = "health",
    event_id: str = "e1",
    origin: Origin = Origin.APP_FACT,
    assertion: bool = False,
    request: bool = False,
    when: datetime = T0,
    confidence: float = 0.8,
) -> Observe:
    return Observe(
        provenance=prov(when),
        observation=observation(
            category,
            data,
            text=text,
            app=app,
            event_id=event_id,
            origin=origin,
            assertion=assertion,
            request=request,
            when=when,
            confidence=confidence,
        ),
    )
