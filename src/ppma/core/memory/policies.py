"""Evidence policies: belief support, promotion evidence and TTL (ADR-0016 §5).

This is **belief support**, not the emitted ``P(command correct as issued)`` of ADR-0006. Command
confidence comes from the ``decide`` port and the calibration layer; an item's support is only an
input to that decision and is never passed to an app as a command's confidence.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from ppma.core.memory.categories import CategorySpec
    from ppma.core.memory.item import MemoryItem


class SupportEstimator(Protocol):
    """Turns supporting and contrary replica counts into an item's confidence."""

    def confidence(self, *, supports: int, contrary: int) -> float: ...


class BetaSupportEstimator(BaseModel):
    """A Beta posterior over supporting vs contrary replicas (ADR-0016 §5).

    ``34 of 36 mornings`` gives ``(1+34)/(2+36) ≈ 0.921``. Only already-distinct replicas are
    counted, so duplicate evidence never inflates the result.
    """

    model_config = ConfigDict(frozen=True)

    prior_supports: float = 1.0
    prior_contrary: float = 1.0

    def confidence(self, *, supports: int, contrary: int) -> float:
        """The posterior mean given ``supports`` and ``contrary`` replicas."""
        total = self.prior_supports + self.prior_contrary + supports + contrary
        return (self.prior_supports + supports) / total


DEFAULT_ESTIMATOR: SupportEstimator = BetaSupportEstimator()


class PromotionEvidence(BaseModel):
    """Why an item was consolidated: the recorded replicas and the policy that passed.

    Promotion is never justified by an arbitrary model score; the authority source is recorded
    when the promotion was authority-bound (ADR-0016 §3).
    """

    model_config = ConfigDict(frozen=True)

    policy: str
    replica_ids: tuple[str, ...]
    distinct_days: int
    supports: int
    contrary: int
    authority: str | None = None


def due_for_deactivation(item: "MemoryItem", spec: "CategorySpec", at: datetime) -> bool:
    """True when an unpinned item's category TTL has elapsed since its last reinforcement."""
    if spec.ttl is None:
        return False
    return at - item.last_reinforced_at >= spec.ttl
