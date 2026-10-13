"""Observations: typed interpret output that decompose turns into memory operations (ADR-0017 §2).

An observation carries the category, the typed claim, the source event and the origin. It does
**not** carry an identity key or an authority flag: the reducer derives identity and verification
from the category schema and the item's known source metadata, never from a model-supplied field.
"""

from pydantic import BaseModel, ConfigDict

from ppma.core.memory.item import Claim
from ppma.core.memory.types import AwareUtc, Origin, SourceRef


class Observation(BaseModel):
    """One domain-agnostic, typed observation with provenance and confidence."""

    model_config = ConfigDict(frozen=True)

    category: str
    claim: Claim
    source: SourceRef
    observed_at: AwareUtc
    origin: Origin = Origin.APP_FACT
    confidence: float = 0.5
    assertion: bool = False
    """An explicit user assertion or correction. Honored only when ``origin`` is ``user``."""
    request: bool = False
    """A user request: its item always surfaces, bypassing the spawn policy (ADR-0019 §4)."""
    always_surface: bool = False
    """The admitted item's surface hint; it does not change its memory category semantics.

    Like ``request``, it bypasses the spawn policy. The category still determines the committed
    memory item and whether it appears in a user-facing view. Demo mail uses an ``episode`` item;
    whether such occurrences belong in memory is tracked in PPMA#122.
    """
    resources: tuple[str, ...] = ()
