"""Internal Missions message protocol v0: typed messages, receipts, snapshots and three ports.

The contract of ADR-0044 and ``docs/specs/missions-message-protocol-v0.md``, implemented as one
narrow shared module. It holds **data and ports only**: no Core, Storage, Runtime, Missions or
HyperAgent import (AGENTS.md invariant 7 and the import-linter contracts), no vendor object, no
credential. ``bootstrap`` wires the ports; Core/Host map internal records at their adapters.

Two directions travel the same envelope: ``MissionToCore`` (Missions propose) and
``CoreToMission`` (committed control, snapshots, route outcomes, authorized input). Every envelope
carries ``message_id`` (a ULID transport idempotency key), ``space``/``task_id``,
``owner_epoch``/``task_revision`` and a discriminated typed ``payload``. ``dispatch_id`` and
``attempt_id`` are either both present (execution-scoped) or both absent (task-scoped); the
per-message pair rule is enforced here, so a half pair can never reach a handler.

Unknown fields are rejected (``extra=forbid``) rather than silently treated as authority, nested
containers are immutable tuples, and ``occurred_at`` must be timezone-aware UTC. Ordering never
uses wall-clock time: it follows committed task revisions for controls and ledger sequence for
event inputs.
"""

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import Ulid

PROTOCOL_VERSION: Literal["0.1"] = "0.1"
"""The internal protocol version; not the north-contract package version."""

_FROZEN = ConfigDict(frozen=True, extra="forbid")


def _require_utc(value: datetime) -> datetime:
    """Reject a naive or non-UTC instant: ordering and provenance are UTC-only."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be timezone-aware UTC")
    return value


AwareUtc = Annotated[datetime, AfterValidator(_require_utc)]
"""A timezone-aware UTC instant."""


# ---------------------------------------------------------------- enums


class SubmitStatus(StrEnum):
    """``SubmitReceipt.status``: durable pending request, committed change, or terminal refusal."""

    RECORDED = "recorded"
    COMMITTED = "committed"
    REJECTED = "rejected"


class DeliveryStatus(StrEnum):
    """``DeliveryReceipt.status``: the inbox took the message in, or refused it."""

    RECEIVED = "received"
    REJECTED = "rejected"


class SnapshotReadStatus(StrEnum):
    """``SnapshotRead.status``; ``not_ready`` never disguises an older view as current."""

    READY = "ready"
    NOT_READY = "not_ready"
    NOT_FOUND = "not_found"
    DENIED = "denied"


class MissionErrorCode(StrEnum):
    """The protocol's structured reason codes (§6); never a bare empty success."""

    INVALID_MESSAGE = "invalid_message"
    UNSUPPORTED_VERSION = "unsupported_version"
    UNKNOWN_TYPE = "unknown_type"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    TASK_NOT_FOUND = "task_not_found"
    REVISION_CONFLICT = "revision_conflict"
    STALE_OWNER = "stale_owner"
    STALE_ATTEMPT = "stale_attempt"
    SCOPE_DENIED = "scope_denied"
    AUTHORIZATION_REQUIRED = "authorization_required"
    CLEARANCE_DENIED = "clearance_denied"
    CAPABILITY_UNSUPPORTED = "capability_unsupported"
    REFERENCE_UNAVAILABLE = "reference_unavailable"
    DEPENDENCY_PENDING = "dependency_pending"
    NOT_READY = "not_ready"
    EXECUTION_UNKNOWN = "execution_unknown"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"


RETRYABLE_CODES: frozenset[MissionErrorCode] = frozenset(
    {
        MissionErrorCode.DEPENDENCY_PENDING,
        MissionErrorCode.NOT_READY,
        MissionErrorCode.REFERENCE_UNAVAILABLE,
        MissionErrorCode.TEMPORARILY_UNAVAILABLE,
    }
)
"""Codes a sender may retry with the same id and body; all others need reread + a new id."""


class RouteOperation(StrEnum):
    """``route.request.operation``."""

    INSTALL = "install"
    RETIRE = "retire"


class RouteState(StrEnum):
    """``route.result.state``: committed is not installed, installed is not active."""

    COMMITTED = "committed"
    INSTALLED = "installed"
    ACTIVE = "active"
    RETIRED = "retired"
    REJECTED = "rejected"


class ControlOperation(StrEnum):
    """``task.control.operation``."""

    START = "start"
    RESUME = "resume"
    PAUSE = "pause"
    UPDATE = "update"
    REVOKE = "revoke"


class ControlResultValue(StrEnum):
    """``control.result.result``: ``applied`` is the control, not external effects succeeding."""

    STOPPED = "stopped"
    APPLIED = "applied"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    UNKNOWN = "unknown"


class ExecutionCondition(StrEnum):
    """Per-attempt execution condition; ``unknown`` is not a pause and not a terminal task."""

    STARTING = "starting"
    RUNNING = "running"
    WAITING = "waiting"
    STOPPED = "stopped"
    FAILED = "failed"
    UNKNOWN = "unknown"


class TaskLifecycle(StrEnum):
    """Task lifecycle (ADR-0044 §6.1); the Worker's own status enum is not replaced by it."""

    READY = "ready"
    RUNNING = "running"
    WAITING = "waiting"
    PAUSING = "pausing"
    PAUSED = "paused"
    REVOKED = "revoked"
    COMPLETED = "completed"
    FAILED = "failed"


class InputPhase(StrEnum):
    """``input.progress.phase``."""

    RECEIVED = "received"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    UNKNOWN = "unknown"


class ContentKind(StrEnum):
    """How a labeled content reference carries its value."""

    TEXT = "text"
    URI = "uri"
    FILE = "file"


# ---------------------------------------------------------------- error + transport


class MissionError(BaseModel):
    """A structured refusal: code, safe explanation, retryability."""

    model_config = _FROZEN

    code: MissionErrorCode
    explanation: str = Field(min_length=1)
    retryable: bool = False


class MissionProtocolError(Exception):
    """A wire message that cannot be turned into a typed message.

    ``error`` carries the code the Gateway answers with: ``unsupported_version``,
    ``unknown_type`` or ``invalid_message``. Validation detail is reduced to field locations and
    error kinds, so a rejected payload is never echoed back inside an explanation.
    """

    def __init__(self, code: MissionErrorCode, explanation: str) -> None:
        self.error = MissionError(
            code=code, explanation=explanation, retryable=code in RETRYABLE_CODES
        )
        super().__init__(explanation)


class MissionTransportError(Exception):
    """A transient inability to record: no durable receipt exists, the sender may retry.

    Raised by a Gateway/Inbox implementation that could not durably persist its receipt or
    pending work. It is never a substitute for a ``rejected`` receipt.
    """


def _safe_detail(exc: ValidationError) -> str:
    """Validation errors as ``loc:kind`` pairs, never the offending input values."""
    parts = [
        f"{'.'.join(str(item) for item in error['loc']) or '<root>'}:{error['type']}"
        for error in exc.errors()
    ]
    return ", ".join(parts[:8]) or "invalid message"


# ---------------------------------------------------------------- value types


class ContentRef(BaseModel):
    """One labeled piece of content or reference; absent labels fail closed at the adapter."""

    model_config = _FROZEN

    kind: ContentKind
    ref: str | None = None
    text: str | None = None
    mime_type: str | None = None
    labels: tuple[Sensitivity, ...] = ()
    source_event_ids: tuple[Ulid, ...] = ()

    @model_validator(mode="after")
    def _check_value(self) -> Self:
        if self.kind is ContentKind.TEXT:
            if not self.text:
                raise ValueError("a text content reference requires text")
        elif not self.ref:
            raise ValueError("a uri/file content reference requires ref")
        return self


class ObservedResource(BaseModel):
    """A resource the app reported, with its stable identity, explicit aliases and version.

    ``canonical_key`` is the connector's stable identity for the app object; ``aliases`` are
    explicit aliases of the same object. Core normalises both to one lock key and never guesses
    equality from a URL string (ADR-0044 §6.2).
    """

    model_config = _FROZEN

    resource_id: str = Field(min_length=1)
    version: str | None = None
    canonical_key: str | None = None
    aliases: tuple[str, ...] = ()


class MatchClause(BaseModel):
    """One AND clause of a route/grant matcher (doc §10.1).

    Only the finite, decidable expression set: exact app/type, the existing grouping field, and
    the event schema's work URI, resource id and resource version. ``labels`` is a multi-value
    contains (all of them must be present), kept separate from single-value identity.
    """

    model_config = _FROZEN

    app: str | None = None
    event_type: str | None = None
    group: str | None = None
    work_uri: str | None = None
    resource_id: str | None = None
    resource_version: str | None = None
    labels: tuple[Sensitivity, ...] = ()


class MissionMatcher(BaseModel):
    """A route/grant matcher: clauses OR together, ``except`` is subtracted (ADR-0044 §6.3)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    clauses: tuple[MatchClause, ...] = Field(min_length=1)
    except_: tuple[MatchClause, ...] = Field(default=(), alias="except")


class TaskSpecUpdate(BaseModel):
    """The whitelist of spec fields a ``task.control update`` may change; never a state delta."""

    model_config = _FROZEN

    work_key: str | None = None
    deadline_at: AwareUtc | None = None
    budget_usd: float | None = Field(default=None, ge=0)
    engine: str | None = None
    model: str | None = None
    tool_scope: tuple[str, ...] | None = None
    reason: str | None = None


class PermissionRequest(BaseModel):
    """A structured permission question a decision request may carry."""

    model_config = _FROZEN

    about: str = Field(min_length=1)
    action: str = Field(min_length=1)
    resource_refs: tuple[str, ...] = ()
    user_answer_ref: str | None = None


class RouteRef(BaseModel):
    """The route a delivered input came from, with the revision that produced it."""

    model_config = _FROZEN

    route_id: str = Field(min_length=1)
    route_revision: int = Field(ge=0)


class AttemptDisposition(BaseModel):
    """One attempt's outcome inside a task-wide revoke result (ADR-0044 §6.4, #1152)."""

    model_config = _FROZEN

    dispatch_id: Ulid
    attempt_id: Ulid
    disposition: ControlResultValue
    diagnostics_ref: str | None = None


class ExecutionCapabilities(BaseModel):
    """Declared execution capabilities; never inferred from "it has a run()" (ADR-0044 §6.5)."""

    model_config = _FROZEN

    inspect: bool = False
    stop: bool = False
    inject: bool = False


class ExecutionBinding(BaseModel):
    """The current dispatch/attempt pair and what it can do (ADR-0044 §6.1)."""

    model_config = _FROZEN

    dispatch_id: Ulid
    attempt_id: Ulid
    status: ExecutionCondition
    status_sequence: int = Field(ge=0)
    start_revision: int = Field(ge=0)
    capabilities: ExecutionCapabilities = Field(default_factory=ExecutionCapabilities)
    liveness_at: AwareUtc | None = None
    handle_ref: str | None = None


class ScopeSummary(BaseModel):
    """A committed grant summary in a snapshot; it authorizes no new data access."""

    model_config = _FROZEN

    scope_id: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    task_revision: int = Field(ge=0)
    expires_at: AwareUtc | None = None
    historical: bool = False


class RouteSummary(BaseModel):
    """A committed route summary, including the exact scan boundary it started at."""

    model_config = _FROZEN

    route_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    route_revision: int = Field(ge=0)
    start_sequence: int = Field(ge=0)
    owner_epoch: int = Field(ge=0)
    state: RouteState
    installed: bool = False


class RetainedAttempt(BaseModel):
    """A retained execution identity, including its original ownership epoch."""

    model_config = _FROZEN
    owner_epoch: int = Field(ge=0)
    dispatch_id: Ulid
    attempt_id: Ulid


class TaskSnapshot(BaseModel):
    """The authorized committed view of one task (§5); ``min_revision`` gates ``not_ready``."""

    model_config = _FROZEN

    space: str = Field(min_length=1)
    task_id: Ulid
    work_key: str = Field(min_length=1)
    worker_key: str = Field(min_length=1)
    partition: str = Field(min_length=1)
    task_revision: int = Field(ge=0)
    owner_epoch: int = Field(ge=0)
    lifecycle: TaskLifecycle
    execution: ExecutionCondition
    binding: ExecutionBinding | None = None
    resource_locks: tuple[str, ...] = ()
    scopes: tuple[ScopeSummary, ...] = ()
    routes: tuple[RouteSummary, ...] = ()
    pending_count: int = Field(default=0, ge=0)
    pending_oldest_at: AwareUtc | None = None
    backlog: bool = False
    capabilities: ExecutionCapabilities = Field(default_factory=ExecutionCapabilities)
    last_control_id: str | None = None
    checkpoint_ref: str | None = None
    workspace_ref: str | None = None
    deadline_at: AwareUtc | None = None
    budget_usd: float | None = Field(default=None, ge=0)
    blocked_reason: str | None = None
    binding_owner_epoch: int | None = Field(default=None, ge=0)
    retained_attempts: tuple[RetainedAttempt, ...] = Field(default=(), max_length=128)
    stopped_attempts: tuple[RetainedAttempt, ...] = Field(default=(), max_length=128)
    task_spec: TaskSpecUpdate | None = None


# ---------------------------------------------------------------- payloads: Missions -> Core


class MessagePayload(BaseModel):
    """Base of every typed payload. Each subclass declares its own literal ``type``."""

    model_config = _FROZEN


class RouteRequestPayload(MessagePayload):
    """``route.request``: install or retire one route inside a committed scope."""

    type: Literal["route.request"] = "route.request"

    scope_id: str = Field(min_length=1)
    operation: RouteOperation
    matcher: MissionMatcher | None = None
    route_id: str | None = None
    reason: str = Field(min_length=1)
    requested_expiry: AwareUtc | None = None
    backfill_start_sequence: int | None = Field(default=None, ge=0)
    backfill_end_sequence: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_operation(self) -> Self:
        if self.operation is RouteOperation.INSTALL:
            if self.matcher is None:
                raise ValueError("install requires an explicit matcher")
        elif not self.route_id:
            raise ValueError("retire requires route_id")
        if (self.backfill_start_sequence is None) != (self.backfill_end_sequence is None):
            raise ValueError("a bounded backfill requires both start and end sequence")
        if (
            self.backfill_start_sequence is not None
            and self.backfill_end_sequence is not None
            and self.backfill_end_sequence < self.backfill_start_sequence
        ):
            raise ValueError("backfill range must not be inverted")
        return self


class ExecutionStatusPayload(MessagePayload):
    """``execution.status``: operational telemetry for the current attempt; never a belief."""

    type: Literal["execution.status"] = "execution.status"

    status: ExecutionCondition
    status_sequence: int = Field(ge=0)
    wait_reason: str | None = None
    observed_resources: tuple[ObservedResource, ...] = ()


class ControlResultPayload(MessagePayload):
    """``control.result``: correlates to a committed control; only ``stopped`` resolves pause."""

    type: Literal["control.result"] = "control.result"

    control_message_id: Ulid
    result: ControlResultValue
    handle_ref: str | None = None
    diagnostics_ref: str | None = None
    attempts: tuple[AttemptDisposition, ...] = ()
    task_scoped: bool = False


class InputProgressPayload(MessagePayload):
    """``input.progress``: one phase of one or more stable input keys, with evidence."""

    type: Literal["input.progress"] = "input.progress"

    delivery_keys: tuple[str, ...] = Field(min_length=1)
    phase: InputPhase
    evidence_refs: tuple[ContentRef, ...] = ()
    resource_versions: tuple[ObservedResource, ...] = ()
    assignment: str | None = None


class MissionReportPayload(MessagePayload):
    """``mission.report``: a bounded report; new facts still go through ingestion and review."""

    type: Literal["mission.report"] = "mission.report"

    report_ref: str = Field(min_length=1)
    source_refs: tuple[ContentRef, ...] = ()
    evidence_refs: tuple[ContentRef, ...] = ()
    dispatch_result_ref: str | None = None
    claimed_processed_input_keys: tuple[str, ...] = ()


class DecisionRequestPayload(MessagePayload):
    """``decision.request``: a durable question whose dependencies must commit before a wake."""

    type: Literal["decision.request"] = "decision.request"

    request_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    reason: str | None = None
    permission_request: PermissionRequest | None = None
    observation_event_ids: tuple[Ulid, ...] = ()
    requires_commits: tuple[str, ...] = ()


MissionToCorePayload = Annotated[
    RouteRequestPayload
    | ExecutionStatusPayload
    | ControlResultPayload
    | InputProgressPayload
    | MissionReportPayload
    | DecisionRequestPayload,
    Field(discriminator="type"),
]

MissionToCoreType = Literal[
    "route.request",
    "execution.status",
    "control.result",
    "input.progress",
    "mission.report",
    "decision.request",
]

MISSION_TO_CORE_TYPES: frozenset[str] = frozenset(
    {
        "route.request",
        "execution.status",
        "control.result",
        "input.progress",
        "mission.report",
        "decision.request",
    }
)


# ---------------------------------------------------------------- payloads: Core/Host -> Missions


class TaskControlPayload(MessagePayload):
    """``task.control``: the only way an execution starts, stops or is updated."""

    type: Literal["task.control"] = "task.control"

    operation: ControlOperation
    control_id: str = Field(min_length=1)
    commit_ref: str = Field(min_length=1)
    snapshot: TaskSnapshot | None = None
    snapshot_ref: str | None = None
    spec: TaskSpecUpdate | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _check_operation(self) -> Self:
        if self.operation is ControlOperation.UPDATE and self.spec is None:
            raise ValueError("update requires a whitelisted spec change")
        if self.operation is not ControlOperation.UPDATE and self.spec is not None:
            raise ValueError("only update carries a spec change")
        return self


class TaskSnapshotPayload(MessagePayload):
    """``task.snapshot``: a committed view; reading it never executes anything."""

    type: Literal["task.snapshot"] = "task.snapshot"

    snapshot: TaskSnapshot


class RouteResultPayload(MessagePayload):
    """``route.result``: where one route request ended, and the boundary it scans from."""

    type: Literal["route.result"] = "route.result"

    request_message_id: Ulid
    scope_id: str = Field(min_length=1)
    state: RouteState
    reason: str | None = None
    route_id: str | None = None
    route_revision: int | None = Field(default=None, ge=0)
    start_sequence: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_route(self) -> Self:
        if self.state is not RouteState.REJECTED:
            if not self.route_id or self.route_revision is None:
                raise ValueError("a committed route result requires route_id and route_revision")
            if (
                self.state in (RouteState.COMMITTED, RouteState.INSTALLED, RouteState.ACTIVE)
                and self.start_sequence is None
            ):
                raise ValueError("a committed route result requires start_sequence")
        elif self.route_id is not None:
            raise ValueError("a rejected route result carries no route_id")
        return self


class EventInputPayload(MessagePayload):
    """``event.input``: one authorized, already-recorded event handed to Missions."""

    type: Literal["event.input"] = "event.input"

    delivery_key: str = Field(min_length=1)
    routes: tuple[RouteRef, ...] = Field(min_length=1)
    event_id: Ulid
    ledger_seq: int = Field(ge=1)
    input_kind: str = "event"
    work_key: str | None = None
    reason: str | None = None
    resources: tuple[ObservedResource, ...] = ()
    content: tuple[ContentRef, ...] = ()


CoreToMissionPayload = Annotated[
    TaskControlPayload | TaskSnapshotPayload | RouteResultPayload | EventInputPayload,
    Field(discriminator="type"),
]

CoreToMissionType = Literal["task.control", "task.snapshot", "route.result", "event.input"]

CORE_TO_MISSION_TYPES: frozenset[str] = frozenset(
    {"task.control", "task.snapshot", "route.result", "event.input"}
)


# ---------------------------------------------------------------- envelopes


class MissionEnvelope(BaseModel):
    """The common envelope of §2. ``type`` and ``payload`` live on the two directions."""

    model_config = _FROZEN

    protocol_version: Literal["0.1"] = PROTOCOL_VERSION
    message_id: Ulid
    space: str = Field(min_length=1)
    task_id: Ulid
    owner_epoch: int = Field(ge=0)
    task_revision: int = Field(ge=0)
    dispatch_id: Ulid | None = None
    attempt_id: Ulid | None = None
    correlation_id: Ulid | None = None
    causation_event_ids: tuple[Ulid, ...] = ()
    occurred_at: AwareUtc

    @model_validator(mode="after")
    def _check_envelope(self) -> Self:
        if (self.dispatch_id is None) != (self.attempt_id is None):
            raise ValueError("dispatch_id and attempt_id are both required or both absent")
        if len(set(self.causation_event_ids)) != len(self.causation_event_ids):
            raise ValueError("causation_event_ids must be unique")
        return self


class MissionToCore(MissionEnvelope):
    """A message Missions submits through ``MissionGateway``."""

    type: MissionToCoreType
    payload: MissionToCorePayload

    @model_validator(mode="after")
    def _check_direction(self) -> Self:
        if self.payload.type != self.type:
            raise ValueError("envelope type and payload type disagree")
        pair = self.dispatch_id is not None
        if isinstance(self.payload, ExecutionStatusPayload) and not pair:
            raise ValueError("execution.status requires the target dispatch/attempt pair")
        if isinstance(self.payload, RouteRequestPayload) and pair:
            raise ValueError("route.request is task-scoped and carries no execution pair")
        if isinstance(self.payload, ControlResultPayload):
            if (self.payload.attempts or self.payload.task_scoped) and pair:
                raise ValueError("a task-scoped revoke result carries no execution pair")
            if not self.payload.attempts and not self.payload.task_scoped and not pair:
                raise ValueError("an execution-specific control result requires the pair")
            if (
                self.payload.task_scoped
                and not self.payload.attempts
                and (self.payload.result is ControlResultValue.STOPPED)
            ):
                raise ValueError("an empty task-scoped result cannot prove a stop")
        if (
            isinstance(self.payload, InputProgressPayload)
            and self.dispatch_id is None
            and self.payload.phase is not InputPhase.RECEIVED
        ):
            raise ValueError("assigned input progress requires the target pair")
        return self


class CoreToMission(MissionEnvelope):
    """A committed message Host delivers through ``MissionInbox``."""

    type: CoreToMissionType
    payload: CoreToMissionPayload

    @model_validator(mode="after")
    def _check_direction(self) -> Self:
        if self.payload.type != self.type:
            raise ValueError("envelope type and payload type disagree")
        pair = self.dispatch_id is not None
        if isinstance(self.payload, TaskControlPayload):
            if self.payload.operation is ControlOperation.REVOKE:
                if pair:
                    raise ValueError("a task-scoped revoke carries no execution pair")
            elif not pair:
                raise ValueError("start/resume/pause/update require the target pair")
        elif isinstance(self.payload, (TaskSnapshotPayload, RouteResultPayload)) and pair:
            raise ValueError("task-scoped messages carry no execution pair")
        return self


MissionMessage = MissionToCore | CoreToMission


def parse_mission_message(raw: Mapping[str, Any]) -> MissionMessage:
    """Validate one raw wire message into its typed direction.

    ``unsupported_version`` and ``unknown_type`` are decided before model validation, so they are
    never flattened into ``invalid_message``; anything else is ``invalid_message``.
    """
    type_ = raw.get("type")
    if not isinstance(type_, str) or type_ not in MISSION_TO_CORE_TYPES | CORE_TO_MISSION_TYPES:
        raise MissionProtocolError(
            MissionErrorCode.UNKNOWN_TYPE, f"unknown mission message type {type_!r}"
        )
    version = raw.get("protocol_version", PROTOCOL_VERSION)
    if version != PROTOCOL_VERSION:
        raise MissionProtocolError(
            MissionErrorCode.UNSUPPORTED_VERSION,
            f"unsupported mission protocol version {version!r}",
        )
    model = MissionToCore if type_ in MISSION_TO_CORE_TYPES else CoreToMission
    try:
        return model.model_validate(dict(raw))
    except ValidationError as exc:
        raise MissionProtocolError(MissionErrorCode.INVALID_MESSAGE, _safe_detail(exc)) from exc


def parse_mission_to_core(raw: Mapping[str, Any]) -> MissionToCore:
    """``parse_mission_message`` restricted to the Missions -> Core direction."""
    message = parse_mission_message(raw)
    if isinstance(message, CoreToMission):
        raise MissionProtocolError(
            MissionErrorCode.UNKNOWN_TYPE, f"{message.type} is not a Missions -> Core message"
        )
    return message


def body_digest(message: MissionMessage) -> str:
    """The content digest of one wire message, so the same id with other content is a conflict.

    ``message_id`` is the transport's idempotency key, so the first answer to an id is final: a
    retry that reuses the id and the body is a duplicate, and one that reuses the id for different
    content is refused with ``idempotency_conflict`` instead of being answered as if it were the
    first message (§9.1). Both sides of the wire compute the digest with this function, over the
    canonical JSON form (sorted keys, no whitespace), so an id is never compared against a digest
    produced by a different rendering.
    """
    rendered = json.dumps(message.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(rendered.encode()).hexdigest()


# ---------------------------------------------------------------- receipts and reads


class SubmitReceipt(BaseModel):
    """The answer to one submit: recorded means durable pending, never approval (§5)."""

    model_config = _FROZEN

    message_id: Ulid
    status: SubmitStatus
    duplicate: bool = False
    commit_ref: str | None = None
    task_revision: int | None = Field(default=None, ge=0)
    owner_epoch: int | None = Field(default=None, ge=0)
    error: MissionError | None = None

    @model_validator(mode="after")
    def _check_status(self) -> Self:
        if self.status is SubmitStatus.REJECTED and self.error is None:
            raise ValueError("a rejected receipt carries a structured error")
        if self.status is SubmitStatus.COMMITTED and self.error is not None:
            raise ValueError("a committed receipt carries no error")
        return self


class DeliveryReceipt(BaseModel):
    """The answer to one delivery: received is inbox receipt, not agent processing (§5)."""

    model_config = _FROZEN

    message_id: Ulid
    status: DeliveryStatus
    delivery_key: str | None = None
    duplicate: bool = False
    error: MissionError | None = None

    @model_validator(mode="after")
    def _check_status(self) -> Self:
        if self.status is DeliveryStatus.REJECTED and self.error is None:
            raise ValueError("a rejected delivery carries a structured error")
        if self.status is not DeliveryStatus.REJECTED and self.error is not None:
            raise ValueError("only a rejected delivery carries an error")
        return self


class SnapshotRead(BaseModel):
    """The result of an authorized snapshot read; ``ready`` always carries the snapshot."""

    model_config = _FROZEN

    status: SnapshotReadStatus
    snapshot: TaskSnapshot | None = None
    error: MissionError | None = None

    @model_validator(mode="after")
    def _check_read(self) -> Self:
        if self.status is SnapshotReadStatus.READY:
            if self.snapshot is None:
                raise ValueError("a ready read carries the snapshot")
        elif self.snapshot is not None:
            raise ValueError("only a ready read carries a snapshot")
        if (
            self.status in (SnapshotReadStatus.NOT_READY, SnapshotReadStatus.DENIED)
            and self.error is None
        ):
            raise ValueError("not_ready and denied carry a structured error")
        return self


def rejected_submit(message_id: str, error: MissionError) -> SubmitReceipt:
    """A terminal rejection receipt for ``message_id``."""
    return SubmitReceipt(message_id=message_id, status=SubmitStatus.REJECTED, error=error)


def error_of(code: MissionErrorCode, explanation: str) -> MissionError:
    """A ``MissionError`` whose retryability follows the protocol's code table."""
    return MissionError(code=code, explanation=explanation, retryable=code in RETRYABLE_CODES)


# ---------------------------------------------------------------- the three ports


class MissionGateway(Protocol):
    """Missions -> Host bridge: authenticate the execution context, then reach Core typed."""

    async def submit(self, message: MissionToCore) -> SubmitReceipt:
        """Record, commit or reject one message; never return false acceptance."""
        ...


class MissionInbox(Protocol):
    """Host -> Missions proxy: committed control, snapshots, route outcomes, authorized input."""

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        """Take one committed message in, or refuse it with a structured reason."""
        ...


class TaskSnapshotReader(Protocol):
    """Missions -> Host bridge: an authorized committed view, never direct Storage access."""

    async def get_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """``ready``/``not_ready``/``not_found``/``denied`` for one task."""
        ...
