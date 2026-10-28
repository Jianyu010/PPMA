"""HyperAgent ports — the interfaces to agents and agent harnesses (ADR-0008, ADR-0026).

``Agent.ask(AskRequest) -> AskAnswer`` is the Epistemic Core's single question shape (spec §13)
and ``Harness.run(DispatchEnvelope) -> DispatchResult`` the mission seam. Protocols only;
implementations in ``ppma.hyper_agent.adapters``. Core code depends on these ports, never on a
vendor SDK.

Modules: ``types`` (shared value types), ``ask`` (the agent port), ``harness`` (the
agent-harness port), ``mission`` (the shared mission answer shape), ``errors`` (failure
classification), ``tasks`` (the ask task registry), ``trust`` (engine trust levels and request
labels, ADR-0033), ``service`` (which kind of work a request is, #154), ``money`` (the S2 monetary
admission terms and the ledger that holds them, #157).
"""

from ppma.hyper_agent.ports.ask import (
    DEFAULT_ASK_SECONDS,
    Agent,
    AnswerShape,
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    Effort,
    HistoryMessage,
    JsonShape,
    LiveInputSource,
    OptionsShape,
    Role,
    TextShape,
    ToolSpec,
)
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    AttachmentError,
    BudgetExhaustedError,
    InferenceError,
    NotClearedError,
    PermanentInferenceError,
    TransientInferenceError,
    UnverifiableBudgetError,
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
    LiveInput,
    LiveInputHarness,
    live_input_of,
)
from ppma.hyper_agent.ports.mission import (
    MissionAnswer,
    ProducedFile,
    Proposed,
    ProposedCommand,
    ProposedPlan,
    WorkspaceMissionAnswer,
)
from ppma.hyper_agent.ports.money import MonetaryLedger, MoneyPolicy, MoneyTerms
from ppma.hyper_agent.ports.service import ServiceClass, service_class
from ppma.hyper_agent.ports.tasks import MEDIA_CLASSES, Task, check_route_key
from ppma.hyper_agent.ports.trust import (
    SENSITIVE,
    EngineTrust,
    TrustLevel,
    request_labels,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

__all__ = [
    "DEFAULT_ASK_SECONDS",
    "MEDIA_CLASSES",
    "SENSITIVE",
    "Agent",
    "AnswerShape",
    "AnswerShapeError",
    "Artifact",
    "AskAnswer",
    "AskBudget",
    "AskRequest",
    "Attachment",
    "AttachmentError",
    "Budget",
    "BudgetExhaustedError",
    "ContextBlock",
    "ContextItem",
    "DispatchEnvelope",
    "DispatchOutcome",
    "DispatchResult",
    "Effort",
    "EngineTrust",
    "Harness",
    "HistoryMessage",
    "InferenceError",
    "JsonShape",
    "LiveInput",
    "LiveInputHarness",
    "LiveInputSource",
    "MissionAnswer",
    "ModelProvenance",
    "MonetaryLedger",
    "MoneyPolicy",
    "MoneyTerms",
    "NotClearedError",
    "OptionsShape",
    "PermanentInferenceError",
    "ProducedFile",
    "Proposed",
    "ProposedCommand",
    "ProposedPlan",
    "Role",
    "ServiceClass",
    "Task",
    "TextShape",
    "ToolSpec",
    "TransientInferenceError",
    "TrustLevel",
    "UnverifiableBudgetError",
    "Usage",
    "WorkspaceMissionAnswer",
    "check_route_key",
    "is_transient",
    "live_input_of",
    "request_labels",
    "service_class",
]
