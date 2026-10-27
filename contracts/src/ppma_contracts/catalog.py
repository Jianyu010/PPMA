"""Every public contract model exported to ``contracts/generated/schemas/``.

Add a model here when it becomes part of the contract; ``make contracts`` exports it.
"""

from pydantic import BaseModel

from ppma_contracts.converse import (
    ConverseDelta,
    ConverseDone,
    ConverseError,
    ConverseRequest,
)
from ppma_contracts.dispatches import DispatchList, DispatchView
from ppma_contracts.envelope import Message, ResourceRef, Source
from ppma_contracts.errors import ErrorResponse
from ppma_contracts.explain import BasisItem, ExplainStep, Explanation
from ppma_contracts.flow import (
    Clearance,
    ClearanceRequest,
    FlowPolicy,
    LabelRequest,
    LabelSetting,
    PendingFlow,
)
from ppma_contracts.held_missions import (
    HeldMissionsResponse,
    HeldMissionView,
    HeldMissionWaiting,
)
from ppma_contracts.holding import HoldingPolicy, TakeOpenRequest, TakeOpenSetting
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    ManifestReceipt,
    PolicyEntry,
    ResourceDecl,
    ToolDecl,
)
from ppma_contracts.memory import MemoryView, MemoryViewList, MemoryViewSummary, Statement
from ppma_contracts.plans import PlanNextStep, PlansResponse, PlanView
from ppma_contracts.standard import (
    AppHolderPayload,
    AppStatusPayload,
    CommandOutcomePayload,
    DispatchUpdatedPayload,
    ImportFinishedPayload,
    ImportFinishedResultPayload,
    ImportItemPayload,
    ImportProgressPayload,
    ImportStartedPayload,
    MemoryUpdatedPayload,
    PolicyChangedPayload,
    PolicySetThresholdArgs,
    ResourcesReadArgs,
    ResourcesReadResult,
    UiAskArgs,
    UiAskResult,
    UiDeliverBriefArgs,
    UiNotifyArgs,
    UserCorrectionPayload,
    UserRequestPayload,
)
from ppma_contracts.tokens import AppToken, AppTokenRequest, AppTokenRevocation
from ppma_contracts.write_scope import (
    AppWriteScope,
    WriteScope,
    WriteTarget,
    WriteTargetInfo,
    WriteTargetRequest,
    WriteTargetsReport,
)

SCHEMA_MODELS: tuple[type[BaseModel], ...] = (
    AppStatusPayload,
    AppHolderPayload,
    # envelope.py — envelope, source and resource ref (docs/contract.md §3)
    ResourceRef,
    Source,
    Message,
    # standard.py — payloads, tool args and results (docs/contract.md §4)
    CommandOutcomePayload,
    UserCorrectionPayload,
    UserRequestPayload,
    PolicyChangedPayload,
    MemoryUpdatedPayload,
    DispatchUpdatedPayload,
    ImportStartedPayload,
    ImportItemPayload,
    ImportFinishedPayload,
    ImportProgressPayload,
    ImportFinishedResultPayload,
    UiNotifyArgs,
    UiAskArgs,
    UiDeliverBriefArgs,
    ResourcesReadArgs,
    PolicySetThresholdArgs,
    UiAskResult,
    ResourcesReadResult,
    # dispatches.py — dispatch views (docs/contract.md §8)
    DispatchView,
    DispatchList,
    # converse.py — converse frames (docs/contract.md §8)
    ConverseRequest,
    ConverseDelta,
    ConverseDone,
    ConverseError,
    # manifest.py — app manifest and execution policy (docs/contract.md §5, §6)
    EventTypeDecl,
    ToolDecl,
    ResourceDecl,
    AppManifest,
    ManifestReceipt,
    PolicyEntry,
    # memory.py — memory view snapshots (docs/contract.md §8)
    Statement,
    MemoryView,
    MemoryViewSummary,
    MemoryViewList,
    # explain.py — decision explanations (docs/contract.md §7, §8)
    BasisItem,
    ExplainStep,
    Explanation,
    # ingest.py — batch ingestion body and result (docs/contract.md §8)
    MessageBatch,
    IngestResult,
    # errors.py — the single error shape (docs/contract.md §8)
    ErrorResponse,
    # tokens.py — app credentials (docs/contract.md §8, ADR-0030)
    AppTokenRequest,
    AppToken,
    AppTokenRevocation,
    # flow.py — flow policy: labels and clearances (docs/contract.md §6a, ADR-0033)
    ClearanceRequest,
    Clearance,
    LabelRequest,
    LabelSetting,
    PendingFlow,
    FlowPolicy,
    # holding.py — who may take open work (docs/contract.md §8, ADR-0039)
    TakeOpenRequest,
    TakeOpenSetting,
    HoldingPolicy,
    # write_scope.py — what PPMA may change inside an app, per target (docs/contract.md §8)
    WriteTargetInfo,
    WriteTargetsReport,
    WriteTarget,
    AppWriteScope,
    WriteScope,
    WriteTargetRequest,
    # plans.py — the Commander's plans as the owner reads them (docs/contract.md §8)
    PlanNextStep,
    PlanView,
    PlansResponse,
    # held_missions.py — missions held for the owner's answers (docs/contract.md §8)
    HeldMissionWaiting,
    HeldMissionView,
    HeldMissionsResponse,
)
