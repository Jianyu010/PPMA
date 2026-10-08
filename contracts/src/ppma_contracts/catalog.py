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
from ppma_contracts.envelope import Message, ResourceRef, Source
from ppma_contracts.errors import ErrorResponse
from ppma_contracts.explain import BasisItem, Explanation
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.jobs import JobList, JobView
from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    ManifestReceipt,
    PolicyEntry,
    ResourceDecl,
    ToolDecl,
)
from ppma_contracts.memory import MemoryView, MemoryViewList, MemoryViewSummary, Statement
from ppma_contracts.standard import (
    CommandOutcomePayload,
    JobUpdatedPayload,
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

SCHEMA_MODELS: tuple[type[BaseModel], ...] = (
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
    JobUpdatedPayload,
    UiNotifyArgs,
    UiAskArgs,
    UiDeliverBriefArgs,
    ResourcesReadArgs,
    PolicySetThresholdArgs,
    UiAskResult,
    ResourcesReadResult,
    # jobs.py — job views (docs/contract.md §8)
    JobView,
    JobList,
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
    Explanation,
    # ingest.py — batch ingestion body and result (docs/contract.md §8)
    MessageBatch,
    IngestResult,
    # errors.py — the single error shape (docs/contract.md §8)
    ErrorResponse,
)
