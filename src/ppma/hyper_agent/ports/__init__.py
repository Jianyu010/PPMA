"""HyperAgent ports — capability interfaces to models and agent harnesses (ADR-0008).

``decide`` (System-1 typed decisions; JEV-class), ``extract``, ``perceive``, ``generate``,
``embed``, ``Harness.run(DispatchEnvelope) -> DispatchResult``, and ``Agent.ask(AskRequest) ->
AskAnswer`` (the Epistemic Core v0's single question shape, spec §13). Protocols only;
implementations in ``ppma.hyper_agent.adapters``. Core code depends on these ports, never on a
vendor SDK.

Modules: ``types`` (shared value types), ``models`` (model capability ports), ``harness``
(agent-harness port), ``ask`` (the agent port), ``errors`` (failure classification).
"""

from ppma.hyper_agent.ports.ask import (
    Agent,
    AnswerShape,
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    JsonShape,
    OptionsShape,
    TextShape,
    ToolSpec,
)
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    InferenceError,
    PermanentInferenceError,
    TransientInferenceError,
    is_transient,
)
from ppma.hyper_agent.ports.harness import (
    Artifact,
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.models import (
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
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

__all__ = [
    "Agent",
    "AnswerShape",
    "AnswerShapeError",
    "Artifact",
    "AskAnswer",
    "AskBudget",
    "AskRequest",
    "Attachment",
    "Budget",
    "ChatMessage",
    "ContextBlock",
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
    "JsonShape",
    "MediaInput",
    "ModelProvenance",
    "OptionsShape",
    "Perceiver",
    "Perception",
    "PermanentInferenceError",
    "TextShape",
    "ToolSpec",
    "TransientInferenceError",
    "Usage",
    "is_transient",
]
