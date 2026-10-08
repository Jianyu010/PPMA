"""Payloads of reserved message types (docs/contract.md §4).

The contract reserves a set of namespaces and defines their payload schemas:
``command.outcome``, ``user.*``, ``policy.*``, ``ppma.*``, ``ui.*``, ``resources.read``
and ``policy.set_threshold``. This module models each payload and registers the set so a
``Message``'s payload can be validated against its declared type.
"""

import builtins
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from pydantic import Field, model_validator

from ppma_contracts.base import (
    ContractModel,
    MessageType,
    NonEmptyStr,
    Probability,
    UtcDatetime,
)
from ppma_contracts.envelope import Kind, Message, ResourceRef
from ppma_contracts.jobs import JobStatus


class OutcomeStatus(StrEnum):
    """How a command turned out (docs/contract.md §4)."""

    EXECUTED = "executed"
    REJECTED = "rejected"
    MODIFIED = "modified"
    EXPIRED = "expired"
    FAILED = "failed"


class OutcomePath(StrEnum):
    """Whether a command was executed without asking, or after asking the user."""

    AUTO = "auto"
    ASKED = "asked"


class CommandOutcomePayload(ContractModel):
    """Result of executing a command, sent as a ``command.outcome`` event."""

    status: OutcomeStatus
    path: OutcomePath
    result: Any = Field(default=None, description="The tool's return value (MCP-style).")
    detail: str | None = Field(default=None, description="Why it was rejected/failed/etc.")
    modified_args: dict[str, Any] | None = Field(
        default=None, description="The arguments actually executed, when modified."
    )

    @model_validator(mode="after")
    def _check_modified_args(self) -> Self:
        if self.status is OutcomeStatus.MODIFIED and self.modified_args is None:
            raise ValueError("modified_args is required when status is 'modified'")
        if self.status is not OutcomeStatus.MODIFIED and self.modified_args is not None:
            raise ValueError("modified_args is only allowed when status is 'modified'")
        return self


class UserCorrectionPayload(ContractModel):
    """A user's authoritative assertion about themselves or a project."""

    text: NonEmptyStr
    statement_id: str | None = Field(default=None, description="Statement being corrected.")
    structured: dict[str, Any] | None = Field(default=None, description="Structured form.")


class UserRequestPayload(ContractModel):
    """An explicit user ask; PPMA decides what it becomes."""

    text: NonEmptyStr
    resources: list[ResourceRef] = Field(default_factory=list)


class PolicyChangedPayload(ContractModel):
    """A user edited an execution-policy entry in an app."""

    tool: MessageType
    threshold: Probability
    always_ask: bool
    pinned: bool


class MemoryUpdatedPayload(ContractModel):
    """A memory view changed; apps should refetch the snapshot."""

    view: NonEmptyStr = Field(description="Name of the changed view (``about_me``).")
    version: int = Field(ge=0, description="Monotonic snapshot version.")


class JobUpdatedPayload(ContractModel):
    """A bounded job changed status."""

    job_id: str
    status: JobStatus
    progress: Probability | None = None


class UiNotifyArgs(ContractModel):
    """Arguments of the standard ``ui.notify`` command."""

    title: NonEmptyStr
    body: str
    link: str | None = None


class UiAskArgs(ContractModel):
    """Arguments of the standard ``ui.ask`` command; the answer is the outcome result."""

    question: NonEmptyStr
    options: list[str] | None = None
    allow_free_text: bool = True

    @model_validator(mode="after")
    def _check_free_text(self) -> Self:
        if self.options is None and not self.allow_free_text:
            raise ValueError("allow_free_text must be True when options is None")
        return self


class UiDeliverBriefArgs(ContractModel):
    """Arguments of the standard ``ui.deliver_brief`` command (job results, digests)."""

    title: NonEmptyStr
    body_markdown: str
    resources: list[ResourceRef] = Field(default_factory=list)


class ResourcesReadArgs(ContractModel):
    """Arguments of the standard ``resources.read`` command (effect none, never asked)."""

    uri: NonEmptyStr


class PolicySetThresholdArgs(ContractModel):
    """Arguments of the standard ``policy.set_threshold`` command (PPMA's learned update)."""

    tool: MessageType
    threshold: Probability
    always_ask: bool = False


class UiAskResult(ContractModel):
    """Return value of ``ui.ask``, carried back in ``CommandOutcomePayload.result``."""

    answer: str
    option_index: int | None = Field(default=None, ge=0)


class ResourcesReadResult(ContractModel):
    """Return value of ``resources.read``: inline text or a short-lived URL."""

    text: str | None = None
    url: str | None = None
    mime_type: str | None = None
    expires_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check_text_or_url(self) -> Self:
        if (self.text is None) == (self.url is None):
            raise ValueError("exactly one of text or url must be set")
        return self


COMMAND_OUTCOME = "command.outcome"
USER_CORRECTION = "user.correction"
USER_REQUEST = "user.request"
POLICY_CHANGED = "policy.changed"
PPMA_MEMORY_UPDATED = "ppma.memory_updated"
PPMA_JOB_UPDATED = "ppma.job_updated"
UI_NOTIFY = "ui.notify"
UI_ASK = "ui.ask"
UI_DELIVER_BRIEF = "ui.deliver_brief"
RESOURCES_READ = "resources.read"
POLICY_SET_THRESHOLD = "policy.set_threshold"


class Direction(StrEnum):
    """Which side of the wire a standard type travels."""

    APP_TO_PPMA = "app_to_ppma"
    PPMA_TO_APP = "ppma_to_app"


@dataclass(frozen=True)
class StandardType:
    """A reserved message type and its payload/result models."""

    type: str
    kind: Kind
    direction: Direction
    payload_model: builtins.type[ContractModel]
    result_model: builtins.type[ContractModel] | None = None


STANDARD_TYPES: Mapping[str, StandardType] = MappingProxyType(
    {
        COMMAND_OUTCOME: StandardType(
            COMMAND_OUTCOME, Kind.EVENT, Direction.APP_TO_PPMA, CommandOutcomePayload
        ),
        USER_CORRECTION: StandardType(
            USER_CORRECTION, Kind.EVENT, Direction.APP_TO_PPMA, UserCorrectionPayload
        ),
        USER_REQUEST: StandardType(
            USER_REQUEST, Kind.EVENT, Direction.APP_TO_PPMA, UserRequestPayload
        ),
        POLICY_CHANGED: StandardType(
            POLICY_CHANGED, Kind.EVENT, Direction.APP_TO_PPMA, PolicyChangedPayload
        ),
        PPMA_MEMORY_UPDATED: StandardType(
            PPMA_MEMORY_UPDATED, Kind.EVENT, Direction.PPMA_TO_APP, MemoryUpdatedPayload
        ),
        PPMA_JOB_UPDATED: StandardType(
            PPMA_JOB_UPDATED, Kind.EVENT, Direction.PPMA_TO_APP, JobUpdatedPayload
        ),
        UI_NOTIFY: StandardType(UI_NOTIFY, Kind.COMMAND, Direction.PPMA_TO_APP, UiNotifyArgs),
        UI_ASK: StandardType(UI_ASK, Kind.COMMAND, Direction.PPMA_TO_APP, UiAskArgs, UiAskResult),
        UI_DELIVER_BRIEF: StandardType(
            UI_DELIVER_BRIEF, Kind.COMMAND, Direction.PPMA_TO_APP, UiDeliverBriefArgs
        ),
        RESOURCES_READ: StandardType(
            RESOURCES_READ,
            Kind.COMMAND,
            Direction.PPMA_TO_APP,
            ResourcesReadArgs,
            ResourcesReadResult,
        ),
        POLICY_SET_THRESHOLD: StandardType(
            POLICY_SET_THRESHOLD,
            Kind.COMMAND,
            Direction.PPMA_TO_APP,
            PolicySetThresholdArgs,
        ),
    }
)


def parse_payload(message: Message) -> ContractModel | None:
    """Validate ``message.payload`` against the schema registered for ``message.type``.

    Tolerant reader (docs/contract.md §3): unknown types return ``None``. A known type
    with a bad payload raises ``pydantic.ValidationError``; a message whose ``kind`` does
    not match the registered kind raises ``ValueError``.
    """
    entry = STANDARD_TYPES.get(message.type)
    if entry is None:
        return None
    if message.kind is not entry.kind:
        raise ValueError(f"{message.type} is a {entry.kind.value} type, got {message.kind.value}")
    return entry.payload_model.model_validate(message.payload)
