"""Payloads of reserved message types (docs/contract.md §4).

The contract reserves a set of namespaces and defines their payload schemas:
``command.outcome``, ``user.*``, ``policy.*``, ``import.*``, ``ppma.*``, ``ui.*``,
``resources.read`` and ``policy.set_threshold``. This module models each payload and registers
the set so a ``Message``'s payload can be validated against its declared type.
"""

import builtins
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import BeforeValidator, Field, ValidationError, model_validator

from ppma_contracts.base import (
    RESERVED_NAMESPACES,
    ContractModel,
    MessageType,
    NonEmptyStr,
    Probability,
    UtcDatetime,
)
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, ResourceRef
from ppma_contracts.ids import Ulid


class AppStatusPayload(ContractModel):
    """An app's upstream availability, independent of its stream connection."""

    state: Literal["ok", "degraded", "disconnected"]
    reason: NonEmptyStr
    since: UtcDatetime


class Holder(StrEnum):
    """Who holds a piece of an app's work (docs/contract.md §4, ADR-0039 point 1).

    The app maps its own notions (an assignee, a claim label, a reply already sent) onto these.
    ``ppma`` is PPMA's own account in the app; a hold PPMA's claim command caused is attributed
    to PPMA by ``causation_id`` whatever this field says (ADR-0039 point 3).
    """

    USER = "user"
    PPMA = "ppma"
    OTHER = "other"
    NONE = "none"
    UNKNOWN = "unknown"


class HoldStrength(StrEnum):
    """``hard``: formally held (assigned, claimed). ``soft``: recent activity only."""

    HARD = "hard"
    SOFT = "soft"


class AppHolderPayload(ContractModel):
    """Who holds one piece of the app's work, as the app sees it now (ADR-0039 point 1).

    Each report states the work's whole current state. An app that adopts ``app.holder`` reports
    every open piece of work it wants gated, ``holder: none`` included; work it never reports is
    not gated. The authenticated source app is authoritative only for its own ``work`` URIs.
    """

    work: NonEmptyStr = Field(
        description="The work's URI in the app, e.g. ``code://github/owner/repo/issues/718``."
    )
    title: str | None = Field(default=None, description="Human-readable title of the work.")
    holder: Holder
    strength: HoldStrength = HoldStrength.HARD
    who: str | None = Field(
        default=None, description="For ``holder: other``: a display name, kept as a fact."
    )
    offered: bool = Field(
        default=False, description="The user handed this work to PPMA in the app."
    )
    closed: bool = Field(default=False, description="The work is finished or abandoned.")
    until: UtcDatetime | None = Field(
        default=None, description="For ``strength: soft``: when the signal lapses."
    )
    since: UtcDatetime | None = Field(
        default=None,
        description="When the current hold began in the app; informational (ADR-0039 point 2).",
    )

    @model_validator(mode="after")
    def _check_holder_fields(self) -> Self:
        if self.who is not None and self.holder != Holder.OTHER:
            raise ValueError("who is only for holder 'other'")
        if self.until is not None and self.strength != HoldStrength.SOFT:
            raise ValueError("until is only for strength 'soft'")
        return self


class OutcomeStatus(StrEnum):
    """How a command turned out (docs/contract.md §4)."""

    EXECUTED = "executed"
    REJECTED = "rejected"
    MODIFIED = "modified"
    EXPIRED = "expired"
    FAILED = "failed"
    DISMISSED = "dismissed"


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
        if self.status is OutcomeStatus.DISMISSED and self.path is not OutcomePath.ASKED:
            raise ValueError("dismissed outcomes must have path 'asked'")
        return self


class CorrectionAction(StrEnum):
    """What a correction naming a statement does to it (docs/contract.md §4, PPMA#1032).

    ``replace``: ``text`` is what is true instead. ``wrong``: the statement is false and ``text``
    says so. ``forget``: PPMA lets the statement go, with nothing in its place. An unknown value
    reads as no action (ADR-0024): the correction is then plain user input.
    """

    REPLACE = "replace"
    WRONG = "wrong"
    FORGET = "forget"


def _known_action(value: object) -> object:
    """An unknown ``action`` reads as none (tolerant reader, ADR-0024)."""
    if isinstance(value, str) and value not in CorrectionAction._value2member_map_:
        return None
    return value


class UserCorrectionPayload(ContractModel):
    """A user's authoritative assertion about themselves or a project."""

    text: NonEmptyStr
    statement_id: str | None = Field(default=None, description="Statement being corrected.")
    structured: dict[str, Any] | None = Field(default=None, description="Structured form.")
    action: Annotated[CorrectionAction | None, BeforeValidator(_known_action)] = Field(
        default=None,
        description="With ``statement_id``: replace, wrong or forget that statement.",
    )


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


class DispatchUpdatedPayload(ContractModel):
    """A bounded dispatch changed status."""

    dispatch_id: Ulid
    status: DispatchStatus
    progress: Probability | None = None


class ImportStartedPayload(ContractModel):
    """An app opened an import session (``import.started``; docs/contract.md §4).

    The envelope's ``correlation_id`` is the ``import_id``: every message carrying it belongs
    to the session until ``import.finished`` or the idle timeout closes it.
    """

    import_id: NonEmptyStr
    source: NonEmptyStr = Field(description="What is imported, free text (``diet history``).")
    expected: int | None = Field(default=None, ge=0, description="Expected item count.")


class ImportItemPayload(ContractModel):
    """Material with no app event type (``import.item``): a file, a note, an export.

    The material itself travels in the envelope's ``resources`` (``ResourceRef``: URI plus
    media type); ``text`` is an optional inline note or caption.
    """

    text: str | None = None


class ImportFinishedPayload(ContractModel):
    """An app closed an import session (``import.finished``); batch intake runs."""

    import_id: NonEmptyStr
    count: int | None = Field(default=None, ge=0, description="Items the app sent, if known.")


class ImportProgressPayload(ContractModel):
    """PPMA's progress on an import session (``ppma.import_progress``), once per chunk."""

    import_id: NonEmptyStr
    chunks_done: int = Field(ge=0)
    chunks_total: int = Field(ge=0)


class ImportFinishedResultPayload(ContractModel):
    """PPMA's final report on an import session (``ppma.import_finished``)."""

    import_id: NonEmptyStr
    events: int = Field(ge=0, description="Messages the session carried.")
    entries_created: int = Field(ge=0, description="Memory entries created from them.")
    failures: list[str] = Field(default_factory=list, description="Chunks or items that failed.")


class UiNotifyArgs(ContractModel):
    """Arguments of the standard ``ui.notify`` command.

    ``severity`` is optional and defaults to ``info`` so existing producers stay valid
    (tolerant reader). PPMA maps its priority bands: high -> ``warning``, medium/low ->
    ``info``; ``critical`` is reserved for an app's own anomaly severity.
    """

    title: NonEmptyStr
    body: str
    link: str | None = None
    severity: Literal["info", "warning", "critical"] = Field(
        default="info",
        description=(
            "Display severity. PPMA maps high priority to 'warning' and medium/low to 'info'; "
            "'critical' is reserved for an app's own anomaly severity."
        ),
    )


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
    """Arguments of the standard ``ui.deliver_brief`` command (dispatch results, digests)."""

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


APP_STATUS = "app.status"
APP_HOLDER = "app.holder"
COMMAND_OUTCOME = "command.outcome"
USER_CORRECTION = "user.correction"
USER_REQUEST = "user.request"
POLICY_CHANGED = "policy.changed"
IMPORT_STARTED = "import.started"
IMPORT_ITEM = "import.item"
IMPORT_FINISHED = "import.finished"
PPMA_MEMORY_UPDATED = "ppma.memory_updated"
PPMA_DISPATCH_UPDATED = "ppma.dispatch_updated"
PPMA_IMPORT_PROGRESS = "ppma.import_progress"
PPMA_IMPORT_FINISHED = "ppma.import_finished"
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
        APP_STATUS: StandardType(APP_STATUS, Kind.EVENT, Direction.APP_TO_PPMA, AppStatusPayload),
        APP_HOLDER: StandardType(APP_HOLDER, Kind.EVENT, Direction.APP_TO_PPMA, AppHolderPayload),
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
        IMPORT_STARTED: StandardType(
            IMPORT_STARTED, Kind.EVENT, Direction.APP_TO_PPMA, ImportStartedPayload
        ),
        IMPORT_ITEM: StandardType(
            IMPORT_ITEM, Kind.EVENT, Direction.APP_TO_PPMA, ImportItemPayload
        ),
        IMPORT_FINISHED: StandardType(
            IMPORT_FINISHED, Kind.EVENT, Direction.APP_TO_PPMA, ImportFinishedPayload
        ),
        PPMA_MEMORY_UPDATED: StandardType(
            PPMA_MEMORY_UPDATED, Kind.EVENT, Direction.PPMA_TO_APP, MemoryUpdatedPayload
        ),
        PPMA_DISPATCH_UPDATED: StandardType(
            PPMA_DISPATCH_UPDATED, Kind.EVENT, Direction.PPMA_TO_APP, DispatchUpdatedPayload
        ),
        PPMA_IMPORT_PROGRESS: StandardType(
            PPMA_IMPORT_PROGRESS, Kind.EVENT, Direction.PPMA_TO_APP, ImportProgressPayload
        ),
        PPMA_IMPORT_FINISHED: StandardType(
            PPMA_IMPORT_FINISHED, Kind.EVENT, Direction.PPMA_TO_APP, ImportFinishedResultPayload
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


def _compact_validation_error(exc: ValidationError) -> str:
    """Compact, one-line summary of a pydantic error list (loc: msg pairs)."""
    errors: Sequence[Any] = exc.errors()
    parts = [
        f"{'.'.join(str(part) for part in error.get('loc', ()))}: {error.get('msg', '')}"
        for error in errors
    ]
    return "; ".join(parts) if parts else str(exc)


def check_inbound(message: Message) -> list[str]:
    """Apply the contract's ingress rules to one message (docs/contract.md §8).

    Returns a list of problem descriptions; an empty list means the message is acceptable. A
    backend runs these over every message of a ``POST /messages`` batch before recording anything
    and rejects the whole batch (422 ``validation_error``) if any message fails. Unknown
    app-namespace types are accepted (tolerant reader, docs/contract.md §3).
    """
    problems: list[str] = []

    if message.is_command:
        problems.append(f"kind must be 'event', got '{message.kind.value}'")
    if message.source.app == "ppma":
        problems.append("source.app must not be 'ppma'")

    entry = STANDARD_TYPES.get(message.type)
    namespace = message.type.partition(".")[0]
    if namespace in RESERVED_NAMESPACES:
        if entry is None:
            problems.append(
                f"type '{message.type}' uses reserved namespace '{namespace}' but is not a "
                "registered standard type"
            )
        elif entry.direction is not Direction.APP_TO_PPMA:
            problems.append(
                f"type '{message.type}' is a {entry.direction.value} type; apps cannot send it"
            )

    if entry is not None and entry.direction is Direction.APP_TO_PPMA:
        try:
            entry.payload_model.model_validate(message.payload)
        except ValidationError as exc:
            problems.append(
                f"invalid payload for '{message.type}': {_compact_validation_error(exc)}"
            )

    if message.type == COMMAND_OUTCOME and message.causation_id is None:
        problems.append("command.outcome requires causation_id")

    return problems
