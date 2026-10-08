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
from ppma_contracts.jobs import JobList, JobView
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
    # envelope (docs/contract.md §3)
    ResourceRef,
    Source,
    Message,
    # standard payloads, tool args and results (docs/contract.md §4)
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
    # job views (docs/contract.md §8)
    JobView,
    JobList,
    # converse (docs/contract.md §8)
    ConverseRequest,
    ConverseDelta,
    ConverseDone,
    ConverseError,
)
