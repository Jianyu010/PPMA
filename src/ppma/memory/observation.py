"""Observations: typed interpret output that decompose turns into memory operations (ADR-0017 §2).

An observation carries the category, the typed claim, the source event and the origin. It does
**not** carry an identity key or an authority flag: the reducer derives identity and verification
from the category schema and the item's known source metadata, never from a model-supplied field.
"""

from pydantic import BaseModel, ConfigDict

from ppma.memory.item import Claim
from ppma.memory.types import AwareUtc, Origin, SourceRef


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
    """An actionable occurrence (e.g. a received mail) surfaces without becoming a belief.

    Like ``request``, it bypasses the spawn policy; unlike a belief category it may be rendered
    only on the surface, never as a user-facing memory statement (ADR-0016 §7, ADR-0018 §4).
    """
    resources: tuple[str, ...] = ()
