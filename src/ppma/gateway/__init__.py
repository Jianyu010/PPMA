"""South ports — capability interfaces to models and agent harnesses (ADR-0008).

``decide`` (System-1 typed decisions; JEV-class), ``extract``, ``perceive``, ``generate``,
``embed``, and ``Harness.run(DispatchEnvelope) -> DispatchResult``. Protocols only; implementations
in ``ppma.adapters``. Core code depends on these ports, never on a vendor SDK.

Modules: ``types`` (shared value types), ``models`` (model capability ports), ``harness``
(agent-harness port).
"""

from ppma.gateway.errors import (
    InferenceError,
    PermanentInferenceError,
    TransientInferenceError,
    is_transient,
)
from ppma.gateway.harness import (
    Artifact,
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.gateway.models import (
    ChatMessage,
    Decider,
    DecideRequest,
    Decision,
    Embedder,
    Embeddings,
    Extraction,
    Extractor,
    GenerateRequest,
    Generation,
    Generator,
    MediaInput,
    Perceiver,
    Perception,
)
from ppma.gateway.types import ModelProvenance, Usage

__all__ = [
    "Artifact",
    "Budget",
    "ChatMessage",
    "ContextItem",
    "DecideRequest",
    "Decider",
    "Decision",
    "DispatchEnvelope",
    "DispatchOutcome",
    "DispatchResult",
    "Embedder",
    "Embeddings",
    "Extraction",
    "Extractor",
    "GenerateRequest",
    "Generation",
    "Generator",
    "Harness",
    "InferenceError",
    "MediaInput",
    "ModelProvenance",
    "Perceiver",
    "Perception",
    "PermanentInferenceError",
    "TransientInferenceError",
    "Usage",
    "is_transient",
]
