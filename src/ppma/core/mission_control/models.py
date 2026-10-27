"""Core-owned mission records (handoff doc §11).

These are the authoritative records behind the ``mission_*`` state keys. Missions never writes
them and never reads them directly: a Mission only ever asks through
:mod:`ppma.common.mission_protocol`, and Core commits the result. Nothing here touches storage,
a model or a clock, so every transition is testable without a peer.

``task lifecycle`` and ``execution condition`` are deliberately separate columns: ``revoked``
with ``execution_unknown`` is a legal, meaningful pair (authorization withdrawn, remote stop
unconfirmed), and neither may be written as ``paused`` (handoff doc §11).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from ppma.common.mission_protocol import (
    AttemptDisposition,
    AwareUtc,
    ContentRef,
    ControlOperation,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    InputPhase,
    MissionError,
    MissionMatcher,
    ObservedResource,
    PermissionRequest,
    RouteState,
    SubmitReceipt,
    TaskLifecycle,
    TaskSpecUpdate,
)
from ppma.core.mission_control import keys, lifecycle
from ppma.core.mission_control.watch import WatchSpec
from ppma_contracts.flow import Sensitivity

__all__ = [
    "SCHEMA_VERSION",
    "CommitRefKind",
    "ControlState",
    "DecisionStatus",
    "DependencyState",
    "InputDisposition",
    "MissionAttempt",
    "MissionControl",
    "MissionDecisionRequest",
    "MissionDependency",
    "MissionInput",
    "MissionInputAttempt",
    "MissionOutbox",
    "MissionQuota",
    "MissionReceipt",
    "MissionRecord",
    "MissionResourceLock",
    "MissionRoute",
    "MissionScan",
    "MissionScope",
    "MissionTask",
    "OutboxKind",
    "OutboxState",
    "is_supported_version",
    "key_of",
    "parse_mission_record",
    "record_model",
]

SCHEMA_VERSION = 1
"""Stored-record schema version; parsed explicitly so a bad record fails loudly (§17)."""

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class InputDisposition(StrEnum):
    """Why a registered input is not being delivered, or that it is being delivered."""

    NONE = "none"
    BLOCKED = "blocked"
    REJECTED = "rejected"
    DISPOSED = "disposed"


class ControlState(StrEnum):
    """A committed control's own progress; delivery receipt never means it was applied."""

    COMMITTED = "committed"
    DELIVERED = "delivered"
    APPLIED = "applied"
    STOPPED = "stopped"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    UNKNOWN = "unknown"

    @property
    def resolved(self) -> bool:
        """Whether a terminal control outcome has been recorded."""
        return self in {
            ControlState.STOPPED,
            ControlState.UNSUPPORTED,
            ControlState.FAILED,
            ControlState.UNKNOWN,
        }


class OutboxKind(StrEnum):
    """What a durable send intent carries; all of them are Host-to-Missions messages."""

    CONTROL = "control"
    ROUTE_RESULT = "route_result"
    SNAPSHOT = "snapshot"
    EVENT_INPUT = "event_input"


class OutboxState(StrEnum):
    """Transport state of one send intent. A restart resumes from the same record (§17)."""

    PENDING = "pending"
    SENT = "sent"
    ACKED = "acked"
    BLOCKED = "blocked"
    DONE = "done"


class DecisionStatus(StrEnum):
    """A durable decision request's progress; a wake is itself a durable intent (§16)."""

    RECORDED = "recorded"
    READY = "ready"
    WOKEN = "woken"
    RESOLVED = "resolved"
    BLOCKED = "blocked"


class DependencyState(StrEnum):
    """Whether one referenced commit really satisfies a decision request (§16)."""

    PENDING = "pending"
    SATISFIED = "satisfied"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class CommitRefKind(StrEnum):
    """The Core-owned sources a ``requires_commits`` string may name."""

    LEDGER = "ledger"
    DECISION = "decision"
    ENTRY = "entry"


class _Record(BaseModel):
    """Base of every stored mission record: frozen, versioned and strict about extra fields."""

    model_config = _FROZEN

    schema_version: int = SCHEMA_VERSION


class MissionTask(_Record):
    """One continuing assignment; it survives pause/resume and several bounded dispatches."""

    task_id: str = Field(min_length=1)
    space: str = Field(min_length=1)
    work_key: str = Field(min_length=1)
    worker_key: str = Field(min_length=1)
    partition: str = Field(min_length=1)
    task_revision: int = Field(ge=0)
    owner_epoch: int = Field(ge=0)
    lifecycle: TaskLifecycle
    execution: ExecutionCondition
    binding: ExecutionBinding | None = None
    capabilities: ExecutionCapabilities = Field(default_factory=ExecutionCapabilities)
    scope_ids: tuple[str, ...] = ()
    resource_locks: tuple[str, ...] = ()
    last_control_id: str | None = None
    checkpoint_ref: str | None = None
    workspace_ref: str | None = None
    deadline_at: AwareUtc | None = None
    budget_usd: float | None = Field(default=None, ge=0)
    blocked_reason: str | None = None
    reasons: tuple[str, ...] = ()
    created_at: AwareUtc
    updated_at: AwareUtc
    managed: bool = False
    source_dispatch_id: str | None = None
    next_spec: TaskSpecUpdate | None = None
    watch: WatchSpec | None = None
    watch_scope_id: str | None = None
    """The scope ``subscribe`` installed for the watch: an extend moves only this grant."""
    watch_route_id: str | None = None
    """The route ``subscribe`` installed for the watch: an extend moves only this delivery."""
    watch_notified_revision: int | None = None
    watch_notified_sequence: int = Field(default=0, ge=0)

    @property
    def alive(self) -> bool:
        """Whether the task still holds its locks and may still receive new input."""
        return self.lifecycle not in {TaskLifecycle.COMPLETED, TaskLifecycle.FAILED}

    @property
    def startable(self) -> bool:
        """Whether a committed start/resume is still lawful for this task (§13.1, L01).

        A task that never ran or whose execution is confirmed stopped may start; a task with a
        recorded attempt whose end is unproven (``execution`` absent, ``unknown``, ``starting``,
        ``running`` or ``waiting``) must not, because a second start would double-execute the work
        (handoff 2026-10-22 §19.2). ``pausing`` and terminal lifecycles are refused by
        ``lifecycle.startable`` itself.
        """
        binding_live = self.binding is not None and self.execution not in {
            ExecutionCondition.STOPPED,
            ExecutionCondition.FAILED,
        }
        return lifecycle.startable(self.lifecycle, binding_live=binding_live)

    @property
    def current_pair(self) -> tuple[str, str] | None:
        """The current dispatch/attempt pair, when one is bound."""
        if self.binding is None:
            return None
        return (self.binding.dispatch_id, self.binding.attempt_id)


class MissionScope(_Record):
    """A granted scope: the set of events a task may subscribe to, plus its limits."""

    scope_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    matcher: MissionMatcher
    granted_decision_id: str = Field(min_length=1)
    authorization_refs: tuple[str, ...] = ()
    effect_authorization_refs: tuple[str, ...] = ()
    expires_at: AwareUtc | None = None
    historical: bool = False
    history_start_sequence: int | None = Field(default=None, ge=0)
    history_end_sequence: int | None = Field(default=None, ge=0)
    task_quota_per_hour: int | None = Field(default=None, ge=0)
    revoked_at: AwareUtc | None = None
    created_at: AwareUtc

    @property
    def live(self) -> bool:
        """Whether the grant still authorizes new routes at all."""
        return self.revoked_at is None


class MissionRoute(_Record):
    """One committed subscription: ``committed -> installed -> active``, then ``retired``."""

    route_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    route_revision: int = Field(ge=0)
    matcher: MissionMatcher
    reason: str = Field(min_length=1)
    about: tuple[str, ...] = ()
    state: RouteState
    start_sequence: int = Field(ge=0)
    backfill_start_sequence: int | None = Field(default=None, ge=0)
    backfill_end_sequence: int | None = Field(default=None, ge=0)
    expires_at: AwareUtc | None = None
    installed_at: AwareUtc | None = None
    activated_at: AwareUtc | None = None
    retired_at: AwareUtc | None = None
    retired_cause: str | None = None
    created_at: AwareUtc

    @property
    def delivering(self) -> bool:
        """Whether this route may still register or deliver new input."""
        return self.state in {RouteState.INSTALLED, RouteState.ACTIVE}


class MissionAttempt(_Record):
    """One recorded start/reattachment; old fenced epochs are kept for reconciliation."""

    attempt_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    dispatch_id: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    condition: ExecutionCondition
    status_sequence: int = Field(default=0, ge=0)
    start_revision: int = Field(ge=0)
    capabilities: ExecutionCapabilities = Field(default_factory=ExecutionCapabilities)
    handle_ref: str | None = None
    liveness_at: AwareUtc | None = None
    stop_requested_at: AwareUtc | None = None
    stop_confirmed_at: AwareUtc | None = None
    stop_deadline_at: AwareUtc | None = None
    inspects: int = Field(default=0, ge=0)
    expected_resources: tuple[ObservedResource, ...] = ()
    reconcile_result: str | None = None
    fenced: bool = False
    created_at: AwareUtc
    ended_at: AwareUtc | None = None
    launch_claimed: bool = False

    @property
    def live(self) -> bool:
        """Whether this attempt may still be running; ``unknown`` counts as possibly live."""
        return self.condition in {
            ExecutionCondition.STARTING,
            ExecutionCondition.RUNNING,
            ExecutionCondition.WAITING,
            ExecutionCondition.UNKNOWN,
        }


class MissionInput(_Record):
    """One logical task input, keyed ``(task_id, event_id, input_kind)`` (§11, §15)."""

    task_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    input_kind: str = Field(default="event", min_length=1)
    ledger_seq: int = Field(ge=0)
    route_refs: tuple[str, ...] = ()
    labels: tuple[Sensitivity, ...] = ()
    content: ContentRef | None = None
    phase: InputPhase = InputPhase.RECEIVED
    disposition: InputDisposition = InputDisposition.NONE
    disposition_reason: str | None = None
    assignment: str | None = None
    backlog: bool = False
    registered_at: AwareUtc
    updated_at: AwareUtc

    @property
    def open(self) -> bool:
        """Whether the input still needs delivery or an accepted processing claim."""
        return self.phase is not InputPhase.PROCESSED and self.disposition not in {
            InputDisposition.BLOCKED,
            InputDisposition.DISPOSED,
            InputDisposition.REJECTED,
        }


class MissionInputAttempt(_Record):
    """One input's progress under one execution assignment; old bindings are never rewritten."""

    input_key: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    binding: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    dispatch_id: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)
    send_message_id: str = Field(min_length=1)
    phase: InputPhase = InputPhase.RECEIVED
    evidence_refs: tuple[ContentRef, ...] = ()
    accepted_verdict: str | None = None
    received_at: AwareUtc | None = None
    processing_at: AwareUtc | None = None
    processed_at: AwareUtc | None = None
    created_at: AwareUtc

    @field_validator("input_key")
    @classmethod
    def _composed_input_key(cls, value: str) -> str:
        """An input key is the composed ``<event>:<kind>`` form, so every address it derives exists.

        ``keys.input_record_key_of`` appends this value to the task's prefix to find the logical
        input the assignment belongs to. A bare event id or a whole re-quoted value would compose a
        record key that never exists, and the settlement would silently do nothing (§321), so the
        shape is refused where the record is built instead.
        """
        keys.parse_input_key(value)
        return value


class MissionControl(_Record):
    """One committed control: target epoch/pair, delivery and result kept apart (§11, §13.2)."""

    control_id: str = Field(min_length=1)
    message_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    operation: ControlOperation
    request_revision: int = Field(ge=0)
    current_epoch: int = Field(ge=0)
    target_epoch: int = Field(ge=0)
    dispatch_id: str | None = None
    attempt_id: str | None = None
    target_attempts: tuple[str, ...] = ()
    commit_ref: str = Field(min_length=1)
    snapshot_ref: str | None = None
    spec: TaskSpecUpdate | None = None
    state: ControlState = ControlState.COMMITTED
    dispositions: tuple[AttemptDisposition, ...] = ()
    stop_deadline_at: AwareUtc | None = None
    inspects: int = Field(default=0, ge=0)
    blocked_reason: str | None = None
    created_at: AwareUtc
    updated_at: AwareUtc

    @property
    def fenced_epoch(self) -> int:
        """The epoch this control targets; a task-wide revoke fences its own epoch (§13.2)."""
        return self.target_epoch


class MissionOutbox(_Record):
    """One durable send intent. Host sends only committed intent and rechecks before egress."""

    message_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    kind: OutboxKind
    body: Mapping[str, Any]
    body_hash: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    dispatch_id: str | None = None
    attempt_id: str | None = None
    control_id: str | None = None
    route_id: str | None = None
    input_key: str | None = None
    required_refs: tuple[str, ...] = ()
    state: OutboxState = OutboxState.PENDING
    attempts: int = Field(default=0, ge=0)
    next_due_at: AwareUtc | None = None
    sent_at: AwareUtc | None = None
    acked_at: AwareUtc | None = None
    blocked_cause: str | None = None
    created_at: AwareUtc
    updated_at: AwareUtc


class MissionReceipt(_Record):
    """The first result computed for one message id in one sender's namespace (§12.1)."""

    sender_key: str = Field(min_length=1)
    message_id: str = Field(min_length=1)
    payload_type: str = Field(min_length=1)
    body_hash: str = Field(min_length=1)
    receipt: SubmitReceipt
    error: MissionError | None = None
    recorded_at: AwareUtc


class MissionDependency(BaseModel):
    """One ``requires_commits`` entry and what Core actually found for it (§16).

    Embedded in its decision request rather than stored under its own key: the doc allows
    merging records when atomicity, authorization and recovery semantics do not change, and a
    dependency's progress is only ever meaningful together with its request (§11).
    """

    model_config = _FROZEN

    ref: str = Field(min_length=1)
    state: DependencyState = DependencyState.PENDING
    detail: str | None = None
    resolved_at: AwareUtc | None = None


class MissionDecisionRequest(_Record):
    """A durable question: new facts ingest first, then Commander wakes (§16)."""

    request_id: str = Field(min_length=1)
    owner_epoch: int | None = None
    task_revision: int | None = None
    task_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    reason: str | None = None
    permission_request: PermissionRequest | None = None
    observation_event_ids: tuple[str, ...] = ()
    requires_commits: tuple[str, ...] = ()
    dependencies: tuple[MissionDependency, ...] = ()
    status: DecisionStatus = DecisionStatus.RECORDED
    wake_ref: str | None = None
    resolution_ref: str | None = None
    blocked_reason: str | None = None
    created_at: AwareUtc
    updated_at: AwareUtc

    @property
    def blocked(self) -> bool:
        """Whether a dependency provably cannot be satisfied."""
        return any(
            dependency.state is DependencyState.FAILED
            or dependency.state is DependencyState.UNAVAILABLE
            for dependency in self.dependencies
        )


class MissionResourceLock(_Record):
    """The Core-owned business mutex for one canonical resource (§13.3)."""

    canonical_key: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    owner_epoch: int = Field(ge=0)
    reason: str | None = None
    acquired_at: AwareUtc
    handed_over_from: str | None = None


class MissionScan(_Record):
    """Per-route installation progress: cursor, backlog and whether live delivery is joined."""

    route_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    route_revision: int = Field(ge=0)
    boundary: int = Field(ge=0)
    cursor: int = Field(ge=0)
    backfill_until: int | None = Field(default=None, ge=0)
    unregistered: int = Field(default=0, ge=0)
    backlog_since: AwareUtc | None = None
    live_joined: bool = False
    updated_at: AwareUtc


class MissionQuota(_Record):
    """The task-wide data-delivery budget, restored across restarts (§15, §18)."""

    task_id: str = Field(min_length=1)
    burst_tokens: float = Field(ge=0)
    capacity: int = Field(ge=0)
    rate_per_hour: int = Field(ge=0)
    refilled_at: AwareUtc
    delivered: int = Field(default=0, ge=0)
    created_at: AwareUtc


MissionRecord = (
    MissionTask
    | MissionScope
    | MissionRoute
    | MissionAttempt
    | MissionInput
    | MissionInputAttempt
    | MissionControl
    | MissionOutbox
    | MissionReceipt
    | MissionDecisionRequest
    | MissionResourceLock
    | MissionScan
    | MissionQuota
)


_PREFIXES: tuple[tuple[str, type[BaseModel]], ...] = (
    ("mission_tasks/", MissionTask),
    ("mission_scopes/", MissionScope),
    ("mission_routes/", MissionRoute),
    ("mission_attempts/", MissionAttempt),
    ("mission_input_attempts/", MissionInputAttempt),
    ("mission_inputs/", MissionInput),
    ("mission_controls/", MissionControl),
    ("mission_outbox/", MissionOutbox),
    ("mission_receipts/", MissionReceipt),
    ("mission_decision_requests/", MissionDecisionRequest),
    ("mission_resource_locks/", MissionResourceLock),
    ("mission_scans/", MissionScan),
    ("mission_quota/", MissionQuota),
)
"""Longest-prefix-first so ``mission_input_attempts`` is not read as ``mission_inputs``."""


def record_model(key: str) -> type[BaseModel] | None:
    """The record model a state key names, or ``None`` when the key is not a mission record."""
    for prefix, model in _PREFIXES:
        if key.startswith(prefix):
            return model
    return None


def key_of(record: MissionRecord) -> str:
    """The one state key ``record`` is stored under: the inverse of :func:`record_model`.

    Every mission record has exactly one canonical key derived from its own identity, so a plan
    (``ppma.core.mission_control.plan``) renders records into state changes and restart recovery
    finds them again without a second index (handoff 2026-10-22 §12.2).
    """
    match record:
        case MissionTask():
            return keys.task_key(record.task_id)
        case MissionScope():
            return keys.scope_key(record.scope_id)
        case MissionRoute():
            return keys.route_key(record.route_id)
        case MissionAttempt():
            return keys.attempt_key(record.attempt_id)
        case MissionInputAttempt():
            return keys.input_attempt_key(record.input_key, record.binding)
        case MissionInput():
            return keys.input_record_key(record.task_id, record.event_id, record.input_kind)
        case MissionControl():
            return keys.control_key(record.control_id)
        case MissionOutbox():
            return keys.outbox_key(record.message_id)
        case MissionReceipt():
            return keys.receipt_key(record.sender_key, record.message_id)
        case MissionDecisionRequest():
            return keys.decision_request_key(record.request_id)
        case MissionResourceLock():
            return keys.lock_key(record.canonical_key)
        case MissionScan():
            return keys.scan_key(record.route_id)
        case MissionQuota():
            return keys.quota_key(record.task_id)
    raise ValueError(f"no mission state key for {type(record).__name__}")


def parse_mission_record(key: str, value: Mapping[str, Any]) -> MissionRecord:
    """Parse a stored record by its key prefix.

    A key that names no mission record, or a value that fails its schema, raises rather than
    returning a partial record: recovery must keep the task blocked instead of releasing a lock
    on a record it only half understood (handoff doc §17, case C04).
    """
    model = record_model(key)
    if model is None:
        raise ValueError(f"not a mission record key: {key}")
    parsed: MissionRecord = TypeAdapter(MissionRecord).validate_python({**value})
    if not isinstance(parsed, model):
        raise ValueError(
            f"mission record key {key} names {model.__name__} "
            f"but the stored value is a {type(parsed).__name__}"
        )
    return parsed


def is_supported_version(value: Mapping[str, Any]) -> bool:
    """Whether a stored record declares the schema version this code understands."""
    version = value.get("schema_version")
    return isinstance(version, int) and version <= SCHEMA_VERSION
