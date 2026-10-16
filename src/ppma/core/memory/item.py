"""Memory items: one face, one current claim, evidence attached as replicas (ADR-0016 §2)."""

import json
from collections.abc import Mapping
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.memory.policies import PromotionEvidence
from ppma.core.memory.types import (
    AwareUtc,
    JsonValue,
    Lifecycle,
    LinkRelation,
    Origin,
    Provenance,
    SourceRef,
    Tier,
)


class Claim(BaseModel):
    """A typed structured payload plus the text a view renders.

    Identity is defined by the category over selected ``data`` fields; conflict and support are
    decided from the canonical value of ``data``, never from the rendered text.
    """

    model_config = ConfigDict(frozen=True)

    text: str
    data: Mapping[str, JsonValue] = Field(default_factory=dict)

    def value_key(self) -> str:
        """A canonical, order-insensitive rendering of ``data`` for value comparison."""
        return json.dumps(dict(self.data), sort_keys=True, separators=(",", ":"), default=str)

    def equivalent(self, other: "Claim") -> bool:
        """True when two claims carry the same structured value, ignoring rendered text."""
        return self.value_key() == other.value_key()

    def quantity(self, field: str) -> float | None:
        """Read ``field`` as a number, accepting a bare number or ``{"value": n, ...}``."""
        raw = self.data.get(field)
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int | float):
            return float(raw)
        if isinstance(raw, dict):
            inner = raw.get("value")
            if isinstance(inner, int | float) and not isinstance(inner, bool):
                return float(inner)
        return None


class Replica(BaseModel):
    """One observation from one ledger event, attached as evidence (ADR-0016 §2).

    ``event_id`` is the dedupe key: the same event never adds a second replica to an item.
    ``confidence`` is the source's self-report kept for provenance; it is never the item's
    confidence. ``supports`` marks a contrary data point of a statistical claim.
    """

    model_config = ConfigDict(frozen=True)

    replica_id: str
    event_id: str
    source: SourceRef
    observed_at: AwareUtc
    claim: Claim
    supports: bool = True
    confidence: float = 0.5
    origin: Origin = Origin.APP_FACT
    created_at: AwareUtc


class Link(BaseModel):
    """A typed relation to another item (ADR-0016 §2). Contradiction links are bidirectional."""

    model_config = ConfigDict(frozen=True)

    relation: LinkRelation
    target_id: str
    note: str | None = None


class MemoryItem(BaseModel):
    """A face: one identity, one current claim, with its evidence as replicas."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    category: str
    identity_key: str
    identity: Mapping[str, str]
    claim: Claim
    replicas: tuple[Replica, ...] = ()
    confidence: float
    tier: Tier
    lifecycle: Lifecycle = Lifecycle.ACTIVE
    supersedes: tuple[str, ...] = ()
    superseded_by: str | None = None
    links: tuple[Link, ...] = ()
    pinned: bool = False
    origin: Origin
    created_at: AwareUtc
    last_reinforced_at: AwareUtc
    promotion_evidence: PromotionEvidence | None = None
    provenance: Provenance

    @property
    def active(self) -> bool:
        """True while the item participates in current memory."""
        return self.lifecycle is Lifecycle.ACTIVE

    def has_replica(self, event_id: str) -> bool:
        """True when evidence from ``event_id`` is already attached."""
        return any(replica.event_id == event_id for replica in self.replicas)

    def has_link(self, relation: LinkRelation, target_id: str) -> bool:
        """True when ``relation -> target_id`` is already recorded."""
        return any(link.relation is relation and link.target_id == target_id for link in self.links)

    def with_replica(self, replica: Replica, at: datetime) -> "MemoryItem":
        """Attach evidence and mark the item reinforced at ``at``."""
        return self.model_copy(
            update={"replicas": (*self.replicas, replica), "last_reinforced_at": at}
        )

    def with_claim(self, claim: Claim, at: datetime) -> "MemoryItem":
        """Overwrite the current claim in place (STM ``replace``), preserving replicas."""
        return self.model_copy(update={"claim": claim, "last_reinforced_at": at})

    def with_confidence(self, confidence: float) -> "MemoryItem":
        """Set the evidence-derived confidence."""
        return self.model_copy(update={"confidence": confidence})

    def with_link(self, link: Link) -> "MemoryItem":
        """Add a link once; repeat links are ignored."""
        if link in self.links:
            return self
        return self.model_copy(update={"links": (*self.links, link)})

    def transition(self, lifecycle: Lifecycle, *, superseded_by: str | None = None) -> "MemoryItem":
        """Move the item to a new lifecycle state, recording the successor when superseded."""
        return self.model_copy(update={"lifecycle": lifecycle, "superseded_by": superseded_by})
