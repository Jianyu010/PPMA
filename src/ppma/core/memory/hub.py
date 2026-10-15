"""Hubs: attention over memory items. Pointers and importance, never claims (ADR-0018 §1-5).

Importance decays lazily from ``(i0, t0, policy)``; no per-tick work. Only threshold crossings are
surfaced, as :class:`TimerIntent`s the integration hands to the scheduler.
"""

import math
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.memory.types import AwareUtc, Provenance


class Band(StrEnum):
    """The attention band of a hub (ADR-0018 §9)."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    RESOLVED = "resolved"


class HubStatus(StrEnum):
    """A hub's exposed status (ADR-0018 §2)."""

    OPEN = "open"
    WATCHING = "watching"
    WAITING_ON_USER = "waiting_on_user"
    RESOLVED = "resolved"


class HubItemRole(StrEnum):
    """Why an item is attached (ADR-0018 §2)."""

    SUBJECT = "subject"
    SUPPORTING = "supporting"
    CONTESTED = "contested"
    GOAL = "goal"


class TimerKind(StrEnum):
    """Which threshold a timer intent watches."""

    BAND_DOWN = "band_down"
    RESOLVE_FLOOR = "resolve_floor"
    HOLD_UNTIL = "hold_until"


class AttentionPolicy(BaseModel):
    """Per-category attention parameters; demo values live here, injected by bootstrap."""

    model_config = ConfigDict(frozen=True)

    half_life: timedelta
    band_high: float = 0.7
    band_medium: float = 0.4
    band_low: float = 0.15
    resolve_floor: float = 0.15
    bump_new_evidence: float = 0.3
    bump_ignored_ask: float = 0.2


class SpawnPolicy(BaseModel):
    """When an active item with no hub may open one (ADR-0018 §4)."""

    model_config = ConfigDict(frozen=True)

    min_priority: float = 0.0
    goal_bonus: float = 0.2


class SurfacePolicies(BaseModel):
    """The surface's injected policy set."""

    model_config = ConfigDict(frozen=True)

    attention: AttentionPolicy = Field(
        default_factory=lambda: AttentionPolicy(half_life=timedelta(hours=36))
    )
    spawn: SpawnPolicy = Field(default_factory=SpawnPolicy)


class HubItem(BaseModel):
    """A pointer from a hub to an item, with a role and the item's identity for matching."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    role: HubItemRole = HubItemRole.SUBJECT
    identity_key: str | None = None


class TimerIntent(BaseModel):
    """A threshold crossing the integration should schedule.

    ``generation`` is the hub's ``crossing_generation`` when the intent was computed; a caller
    discards an intent whose generation no longer matches the hub (ADR-0018 §5).
    """

    model_config = ConfigDict(frozen=True)

    hub_id: str
    kind: TimerKind
    crossing_at: AwareUtc
    generation: int


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


class Hub(BaseModel):
    """A live situation or thread of attention (ADR-0018 §1-2). Holds pointers, not claims."""

    model_config = ConfigDict(frozen=True)

    hub_id: str
    summary: str
    status: HubStatus = HubStatus.OPEN
    items: tuple[HubItem, ...] = ()
    i0: float
    t0: AwareUtc
    policy_id: str = "default"
    open_command_ids: tuple[str, ...] = ()
    dispatch_ids: tuple[str, ...] = ()
    hold_until: AwareUtc | None = None
    crossing_generation: int = 0
    next_crossing_at: AwareUtc | None = None
    provenance: Provenance

    @property
    def pending(self) -> bool:
        """True while any command or dispatch is outstanding; blocks resolution."""
        return bool(self.open_command_ids or self.dispatch_ids)

    def importance_at(self, at: datetime, policy: AttentionPolicy) -> float:
        """Lazy exponential decay of ``i0`` from ``t0`` at ``at``, clamped to [0, 1]."""
        elapsed = (at - self.t0).total_seconds()
        half = policy.half_life.total_seconds()
        if elapsed <= 0 or half <= 0:
            return _clamp(self.i0)
        return _clamp(self.i0 * 0.5 ** (elapsed / half))

    def band_at(self, at: datetime, policy: AttentionPolicy) -> Band:
        """The attention band at ``at``."""
        value = self.importance_at(at, policy)
        if value >= policy.band_high:
            return Band.HIGH
        if value >= policy.band_medium:
            return Band.MEDIUM
        if value >= policy.band_low:
            return Band.LOW
        return Band.RESOLVED

    def with_bump(self, delta: float, at: datetime, policy: AttentionPolicy) -> "Hub":
        """Add ``delta`` to the current importance, clamp, and reset the decay origin to ``at``."""
        current = self.importance_at(at, policy)
        return self.model_copy(update={"i0": _clamp(current + delta), "t0": at})

    def with_item(
        self,
        item_id: str,
        role: HubItemRole = HubItemRole.SUBJECT,
        *,
        identity_key: str | None = None,
    ) -> "Hub":
        """Attach a pointer once; repeat attaches are ignored."""
        if any(entry.item_id == item_id for entry in self.items):
            return self
        entry = HubItem(item_id=item_id, role=role, identity_key=identity_key)
        return self.model_copy(update={"items": (*self.items, entry)})

    def without_item(self, item_id: str) -> "Hub":
        """Detach a pointer, keeping no history on the hub (provenance keeps it)."""
        return self.model_copy(
            update={"items": tuple(e for e in self.items if e.item_id != item_id)}
        )

    def with_status(self, status: HubStatus) -> "Hub":
        return self.model_copy(update={"status": status})

    def with_command(self, command_id: str) -> "Hub":
        if command_id in self.open_command_ids:
            return self
        return self.model_copy(update={"open_command_ids": (*self.open_command_ids, command_id)})

    def without_command(self, command_id: str) -> "Hub":
        return self.model_copy(
            update={"open_command_ids": tuple(c for c in self.open_command_ids if c != command_id)}
        )

    def with_dispatch(self, dispatch_id: str) -> "Hub":
        if dispatch_id in self.dispatch_ids:
            return self
        return self.model_copy(update={"dispatch_ids": (*self.dispatch_ids, dispatch_id)})

    def without_dispatch(self, dispatch_id: str) -> "Hub":
        return self.model_copy(
            update={"dispatch_ids": tuple(d for d in self.dispatch_ids if d != dispatch_id)}
        )

    def _next_threshold(self, at: datetime, policy: AttentionPolicy) -> float | None:
        band = self.band_at(at, policy)
        if band is Band.HIGH:
            return policy.band_high
        if band is Band.MEDIUM:
            return policy.band_medium
        if band is Band.LOW:
            return policy.resolve_floor
        return None

    def crossing_at(self, at: datetime, policy: AttentionPolicy) -> datetime | None:
        """When importance will cross the current band's lower edge, or ``None``."""
        threshold = self._next_threshold(at, policy)
        if threshold is None:
            return None
        current = self.importance_at(at, policy)
        if current <= threshold or threshold <= 0:
            return None
        half = policy.half_life.total_seconds()
        return at + timedelta(seconds=half * math.log2(current / threshold))

    def crossing_kind(self, at: datetime, policy: AttentionPolicy) -> TimerKind | None:
        """The kind of threshold the next crossing is: a band change or the resolve floor."""
        threshold = self._next_threshold(at, policy)
        if threshold is None:
            return None
        if threshold <= policy.resolve_floor + 1e-9:
            return TimerKind.RESOLVE_FLOOR
        return TimerKind.BAND_DOWN

    def with_crossings(self, at: datetime, policy: AttentionPolicy) -> "Hub":
        """Recompute the next crossing and bump the generation, so stale timers are detectable."""
        return self.model_copy(
            update={
                "next_crossing_at": self.crossing_at(at, policy),
                "crossing_generation": self.crossing_generation + 1,
            }
        )
