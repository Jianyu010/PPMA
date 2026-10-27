"""Coordinate local execution from Core-authorized task snapshots and controls.

The manager is a cache and execution coordinator only. It never persists task state or treats a
local observation as a committed lifecycle transition. The Host adapter maps these internal
projections to the shared Missions message protocol when that boundary is wired.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.hyper_agent.ports.harness import DispatchEnvelope
from ppma.missions.execution import (
    ExecutionControl,
    ExecutionState,
    StopConfirmation,
    StopRequest,
    confirm_stop,
)


class TaskLifecycle(StrEnum):
    """Committed task lifecycle values exposed by Core snapshots."""

    READY = "ready"
    RUNNING = "running"
    WAITING = "waiting"
    PAUSING = "pausing"
    PAUSED = "paused"
    REVOKED = "revoked"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ExecutionBinding:
    """Core/Host-authorized inputs needed to start one bounded execution attempt."""

    envelope: DispatchEnvelope
    dispatch_id: str
    attempt_id: str


@dataclass(frozen=True, slots=True)
class AttemptReference:
    """Committed identity of an execution that may still need stop reconciliation."""

    owner_epoch: int
    dispatch_id: str
    attempt_id: str

    def __post_init__(self) -> None:
        if self.owner_epoch < 0 or not self.dispatch_id or not self.attempt_id:
            raise ValueError("attempt reference identity and owner epoch must be valid")


MAX_RETAINED_ATTEMPTS = 128
MAX_INPUT_DELIVERIES_PER_KEY = 32


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    """Missions' minimal cache of an authorized Core-owned task snapshot."""

    space: str
    task_id: str
    task_revision: int
    owner_epoch: int
    lifecycle: TaskLifecycle
    dispatch_id: str | None = None
    attempt_id: str | None = None
    last_applied_control_id: str | None = None
    can_inject: bool = False
    attempt_owner_epoch: int | None = None
    retained_attempts: tuple[AttemptReference, ...] = ()
    pending_start_control_id: str | None = None
    confirmed_stopped_attempts: tuple[AttemptReference, ...] = ()

    @property
    def execution_epoch(self) -> int:
        """Owner epoch of the retained attempt, which may predate revocation."""
        return self.owner_epoch if self.attempt_owner_epoch is None else self.attempt_owner_epoch

    @property
    def attempt_references(self) -> tuple[AttemptReference, ...]:
        """Return all distinct retained attempts, including the legacy current-attempt fields."""
        references = list(self.retained_attempts)
        if self.dispatch_id is not None and self.attempt_id is not None:
            references.append(
                AttemptReference(self.execution_epoch, self.dispatch_id, self.attempt_id)
            )
        return tuple(dict.fromkeys(references))

    def __post_init__(self) -> None:
        """Reject incomplete identities and impossible execution bindings."""
        if not self.space or not self.task_id or self.task_revision < 0 or self.owner_epoch < 0:
            raise ValueError("task snapshot identity and counters must be valid")
        if (self.dispatch_id is None) != (self.attempt_id is None):
            raise ValueError("snapshot dispatch_id and attempt_id must be present together")
        if self.attempt_owner_epoch is not None and (
            self.dispatch_id is None or not 0 <= self.attempt_owner_epoch <= self.owner_epoch
        ):
            raise ValueError(
                "attempt owner epoch requires a binding and cannot exceed current epoch"
            )
        if len(self.retained_attempts) > MAX_RETAINED_ATTEMPTS:
            raise ValueError(f"snapshot may retain at most {MAX_RETAINED_ATTEMPTS} attempts")
        if len(set(self.retained_attempts)) != len(self.retained_attempts):
            raise ValueError("snapshot retained attempts must be unique")
        if any(reference.owner_epoch > self.owner_epoch for reference in self.retained_attempts):
            raise ValueError("retained attempt owner epoch cannot exceed current epoch")
        if len(self.attempt_references) > MAX_RETAINED_ATTEMPTS:
            raise ValueError(f"snapshot may retain at most {MAX_RETAINED_ATTEMPTS} attempts")
        if len(self.confirmed_stopped_attempts) > MAX_RETAINED_ATTEMPTS or any(
            reference.owner_epoch > self.owner_epoch
            for reference in self.confirmed_stopped_attempts
        ):
            raise ValueError("confirmed stop references exceed bounds or name a future epoch")
        if self.pending_start_control_id is not None and (
            not self.pending_start_control_id
            or self.lifecycle is not TaskLifecycle.RUNNING
            or self.dispatch_id is None
        ):
            raise ValueError("pending start requires a running task with a committed binding")


class ControlOperation(StrEnum):
    """Lifecycle operations derived from a committed Host control message."""

    START = "start"
    RESUME = "resume"
    PAUSE = "pause"
    REVOKE = "revoke"
    UPDATE = "update"


@dataclass(frozen=True, slots=True)
class TaskControl:
    """A Host-verified projection of a Core-committed task control.

    For revoke, owner_epoch is the fenced epoch, not the snapshot's current epoch. The Host
    verifies commit_ref against the durable revocation intent before constructing this object.
    """

    control_id: str
    operation: ControlOperation
    space: str
    task_id: str
    task_revision: int
    owner_epoch: int
    binding: ExecutionBinding | None = None
    target_dispatch_id: str | None = None
    target_attempt_id: str | None = None
    commit_ref: str | None = None
    specification: str | None = None

    def __post_init__(self) -> None:
        """Enforce task-scoped versus execution-scoped control identity rules."""
        if not self.control_id or not self.space or not self.task_id:
            raise ValueError("control identity fields must be non-empty")
        if self.task_revision < 0 or self.owner_epoch < 0:
            raise ValueError("control revision and owner epoch must be non-negative")
        has_dispatch = self.target_dispatch_id is not None
        has_attempt = self.target_attempt_id is not None
        if has_dispatch != has_attempt:
            raise ValueError("target dispatch_id and attempt_id must be present together")
        if self.operation in (ControlOperation.START, ControlOperation.RESUME):
            if self.binding is None or has_dispatch:
                raise ValueError("start/resume requires a new binding and no target attempt")
        elif self.operation in (ControlOperation.PAUSE, ControlOperation.UPDATE):
            if not has_dispatch or self.binding is not None:
                raise ValueError("pause requires exactly one target attempt")
        elif self.binding is not None or has_dispatch:
            raise ValueError("revoke is task-scoped and cannot carry an execution binding")


class MissionExecutionDriver(ExecutionControl, Protocol):
    """Start an authorized attempt and control/inspect its delegated process."""

    async def start(self, binding: ExecutionBinding) -> None: ...


class InputInjector(Protocol):
    """Optional live-input capability for a running delegated attempt."""

    async def inject(self, dispatch_id: str, attempt_id: str, message: "TaskInput") -> bool: ...


@dataclass(frozen=True, slots=True)
class TaskInput:
    """A Core-authorized event copy; pending retention remains owned by Core."""

    task_id: str
    owner_epoch: int
    event_id: str
    ledger_sequence: int
    input_kind: str
    content_ref: str
    dispatch_id: str | None = None
    attempt_id: str | None = None

    @property
    def delivery_key(self) -> tuple[str, str, str]:
        """Stable idempotency key shared by overlapping subscriptions."""
        return (self.task_id, self.event_id, self.input_kind)

    def __post_init__(self) -> None:
        if (
            not self.task_id
            or not self.event_id
            or not self.input_kind
            or not self.content_ref
            or self.owner_epoch < 0
            or self.ledger_sequence < 0
        ):
            raise ValueError("task input identity and references must be valid")
        if (self.dispatch_id is None) != (self.attempt_id is None):
            raise ValueError("input dispatch_id and attempt_id must be present together")


class InputDisposition(StrEnum):
    """Inbox receipt outcome; none of these values mean the agent processed the input."""

    RECEIVED = "received"
    DEFERRED = "deferred"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class InputDeliveryResult:
    """Missions inbox result keyed to Core's durable pending input."""

    delivery_key: tuple[str, str, str]
    disposition: InputDisposition
    duplicate: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _AcceptedInput:
    message: TaskInput
    deliveries: OrderedDict[tuple[int, str | None, str | None], InputDeliveryResult]


@dataclass(frozen=True, slots=True)
class _CachedControl:
    control: TaskControl
    result: "TaskControlResult"


class ControlResultKind(StrEnum):
    """What the Host adapter should report to Core after local handling."""

    APPLIED = "applied"
    STOPPED = "stopped"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    UNKNOWN = "unknown"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class TaskControlResult:
    """A result proposal for Host/Core; it is not an authoritative task update."""

    control_id: str
    kind: ControlResultKind
    task_id: str
    owner_epoch: int
    dispatch_id: str | None = None
    attempt_id: str | None = None
    stop_confirmation: StopConfirmation | None = None
    attempt_dispositions: tuple["AttemptStopDisposition", ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AttemptStopDisposition:
    """Stop reconciliation for one locally known attempt during task-wide revocation."""

    owner_epoch: int
    dispatch_id: str
    attempt_id: str
    confirmation: StopConfirmation


class TaskManager:
    """Cache committed task snapshots and coordinate their local execution attempts."""

    def __init__(
        self,
        execution: MissionExecutionDriver,
        *,
        report: Callable[[TaskControlResult], Awaitable[None]],
        input_injector: InputInjector | None = None,
        stop_timeout: float = 30.0,
        stop_inspection_interval: float = 10.0,
        stop_max_inspections: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._execution = execution
        self._profiler = profiling.profiler
        self._input_injector = input_injector
        self._report = report
        self._stop_timeout = stop_timeout
        self._stop_inspection_interval = stop_inspection_interval
        self._stop_max_inspections = stop_max_inspections
        self._sleep = sleep
        self._snapshots: dict[tuple[str, str], TaskSnapshot] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._input_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._handled: dict[tuple[str, str], OrderedDict[str, _CachedControl]] = {}
        self._revoked_epochs: set[tuple[str, str, int]] = set()
        self._unresolved_revocations: set[tuple[str, str, int]] = set()
        self._active_attempts: dict[tuple[str, str], dict[tuple[int, str, str], None]] = {}
        self._locally_started: set[tuple[str, str, int, str, str]] = set()
        self._confirmed_stopped: set[tuple[str, str, int, str, str]] = set()
        self._stopping_attempts: set[tuple[str, str, int, str, str]] = set()
        self._stop_in_flight: set[tuple[str, str, int, str, str]] = set()
        self._reconciling: set[tuple[str, str]] = set()
        self._deferred_snapshots: dict[tuple[str, str], TaskSnapshot] = {}
        self._inputs: dict[tuple[str, str], OrderedDict[tuple[str, str, str], _AcceptedInput]] = {}

    def snapshot(self, space: str, task_id: str) -> TaskSnapshot | None:
        """Return the latest cached committed snapshot, if one has been applied."""
        return self._snapshots.get((space, task_id))

    def apply_snapshot(self, snapshot: TaskSnapshot) -> bool:
        """Apply a non-stale Core snapshot without starting, stopping or replaying work."""
        key = (snapshot.space, snapshot.task_id)
        current = self._deferred_snapshots.get(key, self._snapshots.get(key))
        if current is not None and (
            snapshot.task_revision < current.task_revision
            or snapshot.owner_epoch < current.owner_epoch
        ):
            return False
        if (
            current is not None
            and snapshot.owner_epoch == current.owner_epoch
            and snapshot.task_revision == current.task_revision
        ):
            if _snapshot_metadata(snapshot) != _snapshot_metadata(current):
                return False
            if (
                current.pending_start_control_id is not None
                and snapshot.pending_start_control_id is not None
                and current.pending_start_control_id != snapshot.pending_start_control_id
            ):
                return False
            try:
                snapshot = _with_merged_attempts(current, snapshot)
            except ValueError:
                return False
        if key in self._reconciling:
            previous = self._deferred_snapshots.get(key, self._snapshots.get(key))
            self._observe_snapshot_attempt(snapshot, previous)
            self._deferred_snapshots[key] = snapshot
            return True
        self._apply_snapshot_now(snapshot)
        return True

    def _apply_snapshot_now(self, snapshot: TaskSnapshot) -> None:
        """Update snapshot and attempt projections without awaiting another operation."""
        key = (snapshot.space, snapshot.task_id)
        previous = self._snapshots.get(key)
        self._snapshots[key] = snapshot
        self._observe_snapshot_attempt(snapshot, previous)
        self._revoked_epochs = {
            revoked
            for revoked in self._revoked_epochs
            if revoked[:2] != key or revoked[2] >= snapshot.owner_epoch
        }

    def _observe_snapshot_attempt(
        self, snapshot: TaskSnapshot, previous: TaskSnapshot | None = None
    ) -> None:
        """Retain attempt evidence even when the full snapshot is queued during revocation."""
        key = (snapshot.space, snapshot.task_id)
        for reference in snapshot.confirmed_stopped_attempts:
            identity = (
                snapshot.space,
                snapshot.task_id,
                reference.owner_epoch,
                reference.dispatch_id,
                reference.attempt_id,
            )
            self._confirmed_stopped.add(identity)
            self._active_attempts.get(key, {}).pop(identity[2:], None)
            self._stopping_attempts.discard(identity)
            self._locally_started.discard(identity)
        if snapshot.lifecycle in (TaskLifecycle.PAUSED, TaskLifecycle.COMPLETED):
            # These lifecycle states account for the explicitly bound current attempt.
            # FAILED may reflect a deadline or policy outcome while execution is still alive.
            ended_attempt = (
                (snapshot.execution_epoch, snapshot.dispatch_id, snapshot.attempt_id)
                if snapshot.dispatch_id is not None and snapshot.attempt_id is not None
                else None
            )
            if ended_attempt is not None:
                identity = (snapshot.space, snapshot.task_id, *ended_attempt)
                self._active_attempts.get(key, {}).pop(ended_attempt, None)
                self._stopping_attempts.discard(identity)
                self._confirmed_stopped.add(identity)
                self._locally_started.discard(identity)
        active_attempts = {
            (reference.owner_epoch, reference.dispatch_id, reference.attempt_id)
            for reference in snapshot.retained_attempts
        }
        if (
            snapshot.lifecycle
            in (
                TaskLifecycle.RUNNING,
                TaskLifecycle.WAITING,
                TaskLifecycle.PAUSING,
                TaskLifecycle.REVOKED,
                TaskLifecycle.FAILED,
            )
            and snapshot.dispatch_id is not None
            and snapshot.attempt_id is not None
        ):
            active_attempts.add(
                (snapshot.execution_epoch, snapshot.dispatch_id, snapshot.attempt_id)
            )
        for attempt in active_attempts:
            identity = (snapshot.space, snapshot.task_id, *attempt)
            if identity in self._confirmed_stopped:
                continue
            self._active_attempts.setdefault(key, {})[attempt] = None
            if (
                previous is not None
                and previous.task_revision < snapshot.task_revision
                and previous.lifecycle
                in (TaskLifecycle.PAUSED, TaskLifecycle.PAUSING, TaskLifecycle.READY)
                and previous.dispatch_id == snapshot.dispatch_id
                and previous.attempt_id == snapshot.attempt_id
                and identity not in self._stop_in_flight
            ):
                self._stopping_attempts.discard(identity)

    async def handle(self, control: TaskControl) -> TaskControlResult:
        """Handle one committed control and report its result without changing Core state."""
        key = (control.space, control.task_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self._handled.setdefault(key, OrderedDict())
            prior = cached.get(control.control_id)
            if prior is not None:
                cached.move_to_end(control.control_id)
                if prior.control != control:
                    conflict = TaskControlResult(
                        control.control_id,
                        ControlResultKind.FAILED,
                        control.task_id,
                        control.owner_epoch,
                        reason="control ID conflicts with an earlier request",
                    )
                    await self._report(conflict)
                    return conflict
                # Submission is idempotent at the Host/Core boundary; retry the same report ID.
                await self._report(prior.result)
                return prior.result

            snapshot = self._snapshots.get(key)
            if snapshot is None:
                return await self._finish(
                    key,
                    control,
                    self._reject(control, ControlResultKind.UNKNOWN, "snapshot unavailable"),
                )
            is_revoke = control.operation is ControlOperation.REVOKE
            if is_revoke and (not control.commit_ref or not control.commit_ref.strip()):
                return await self._finish(
                    key,
                    control,
                    self._reject(
                        control, ControlResultKind.FAILED, "committed revocation reference missing"
                    ),
                )
            if is_revoke:
                valid_epoch = control.owner_epoch < snapshot.owner_epoch
            else:
                valid_epoch = control.owner_epoch == snapshot.owner_epoch
            if not valid_epoch:
                reason = "owner epoch mismatch"
                if control.owner_epoch > snapshot.owner_epoch:
                    reason = "snapshot is behind control owner epoch"
                elif is_revoke and control.owner_epoch == snapshot.owner_epoch:
                    reason = "snapshot has not advanced to revoke epoch"
                return await self._finish(
                    key,
                    control,
                    self._reject(control, ControlResultKind.STALE, reason),
                )
            # Revocation is an irrevocable stop intent. A later committed snapshot must not
            # obsolete it; ordinary controls still require their exact current revision.
            if control.task_revision > snapshot.task_revision or (
                not is_revoke and control.task_revision < snapshot.task_revision
            ):
                reason = (
                    "task revision is stale"
                    if control.task_revision < snapshot.task_revision
                    else "snapshot is behind control revision"
                )
                kind = (
                    ControlResultKind.STALE
                    if control.task_revision < snapshot.task_revision
                    else ControlResultKind.UNKNOWN
                )
                return await self._finish(key, control, self._reject(control, kind, reason))
            if (
                not is_revoke
                and control.operation in (ControlOperation.START, ControlOperation.RESUME)
                and snapshot.last_applied_control_id == control.control_id
            ):
                dispatch_id = control.binding.dispatch_id if control.binding else None
                attempt_id = control.binding.attempt_id if control.binding else None
                result = TaskControlResult(
                    control.control_id,
                    ControlResultKind.APPLIED,
                    control.task_id,
                    control.owner_epoch,
                    dispatch_id=dispatch_id,
                    attempt_id=attempt_id,
                    reason="already applied according to committed snapshot",
                )
                return await self._finish(key, control, result)

            if control.operation in (ControlOperation.START, ControlOperation.RESUME):
                result = await self._start(control, snapshot)
            elif control.operation is ControlOperation.UPDATE:
                confirmed = any(
                    item.owner_epoch == control.owner_epoch
                    and item.dispatch_id == control.target_dispatch_id
                    and item.attempt_id == control.target_attempt_id
                    for item in snapshot.confirmed_stopped_attempts
                )
                kind = (
                    ControlResultKind.APPLIED
                    if snapshot.lifecycle is TaskLifecycle.PAUSED
                    and confirmed
                    and control.specification is not None
                    else ControlResultKind.UNSUPPORTED
                )
                result = self._reject(control, kind, "specification recorded for next attempt")
            elif control.operation is ControlOperation.PAUSE:
                result = await self._pause(control, snapshot)
            else:
                result = await self._revoke(control, snapshot)
            return await self._finish(key, control, result)

    async def deliver_input(self, space: str, message: TaskInput) -> InputDeliveryResult:
        """Accept a Core-authorized input copy or defer it to a later bounded turn.

        The Core retains the durable pending record until it accepts explicit processing progress.
        This method only acknowledges inbox receipt and keeps a process-local deduplication cache;
        replay after restart still uses the same delivery key.
        """
        with self._profiler.span("missions.input", component=Component.MISSIONS):
            return await self._accept_input(space, message)

    async def _accept_input(self, space: str, message: TaskInput) -> InputDeliveryResult:
        key = (space, message.task_id)
        lock = self._input_locks.setdefault(key, asyncio.Lock())
        async with lock:
            inputs = self._inputs.setdefault(key, OrderedDict())
            previous = inputs.get(message.delivery_key)
            if previous is not None:
                if _input_body(previous.message) != _input_body(message):
                    return InputDeliveryResult(
                        message.delivery_key,
                        InputDisposition.REJECTED,
                        reason="delivery key conflicts with an earlier input",
                    )
                target = (message.owner_epoch, message.dispatch_id, message.attempt_id)
                prior_delivery = previous.deliveries.get(target)
                if (
                    prior_delivery is not None
                    and prior_delivery.disposition is not InputDisposition.DEFERRED
                ):
                    return InputDeliveryResult(
                        message.delivery_key,
                        prior_delivery.disposition,
                        duplicate=True,
                        reason=prior_delivery.reason,
                    )

            snapshot = self._snapshots.get(key)
            if snapshot is None:
                return InputDeliveryResult(
                    message.delivery_key,
                    InputDisposition.REJECTED,
                    reason="snapshot unavailable",
                )
            if message.owner_epoch != snapshot.owner_epoch:
                if message.owner_epoch > snapshot.owner_epoch:
                    return InputDeliveryResult(
                        message.delivery_key,
                        InputDisposition.REJECTED,
                        reason="snapshot is behind input owner epoch",
                    )
                return self._cache_input(
                    key, message, InputDisposition.REJECTED, "owner epoch mismatch"
                )
            if (space, message.task_id, message.owner_epoch) in self._revoked_epochs:
                return self._cache_input(
                    key, message, InputDisposition.REJECTED, "owner epoch is revoked"
                )
            if message.dispatch_id is None:
                return self._cache_input(
                    key, message, InputDisposition.DEFERRED, "queued for a later authorized turn"
                )
            if (message.dispatch_id, message.attempt_id) != (
                snapshot.dispatch_id,
                snapshot.attempt_id,
            ) or message.owner_epoch != snapshot.execution_epoch:
                return InputDeliveryResult(
                    message.delivery_key,
                    InputDisposition.REJECTED,
                    reason="attempt binding mismatch; snapshot may need to catch up",
                )
            if snapshot.lifecycle not in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING):
                return self._cache_input(
                    key, message, InputDisposition.DEFERRED, "task is not accepting live input"
                )
            if not snapshot.can_inject or self._input_injector is None:
                return self._cache_input(
                    key, message, InputDisposition.DEFERRED, "live input injection unsupported"
                )
            if message.attempt_id is None:
                return self._cache_input(
                    key, message, InputDisposition.REJECTED, "attempt ID missing"
                )
            attempt_key = (
                space,
                message.task_id,
                message.owner_epoch,
                message.dispatch_id,
                message.attempt_id,
            )
            if attempt_key in self._stopping_attempts or attempt_key in self._confirmed_stopped:
                return self._cache_input(
                    key, message, InputDisposition.DEFERRED, "execution is stopping or stopped"
                )
            try:
                accepted = await self._input_injector.inject(
                    message.dispatch_id, message.attempt_id, message
                )
            except Exception:
                accepted = False
            if not accepted:
                return self._cache_input(
                    key, message, InputDisposition.DEFERRED, "execution did not accept input"
                )
            return self._cache_input(key, message, InputDisposition.RECEIVED)

    def _cache_input(
        self,
        key: tuple[str, str],
        message: TaskInput,
        disposition: InputDisposition,
        reason: str | None = None,
    ) -> InputDeliveryResult:
        result = InputDeliveryResult(message.delivery_key, disposition, reason=reason)
        inputs = self._inputs.setdefault(key, OrderedDict())
        accepted = inputs.get(message.delivery_key)
        if accepted is None:
            accepted = _AcceptedInput(message, OrderedDict())
            inputs[message.delivery_key] = accepted
        target = (message.owner_epoch, message.dispatch_id, message.attempt_id)
        if (
            target not in accepted.deliveries
            and len(accepted.deliveries) >= MAX_INPUT_DELIVERIES_PER_KEY
        ):
            return InputDeliveryResult(
                message.delivery_key,
                InputDisposition.DEFERRED,
                reason="delivery receipt capacity reached",
            )
        accepted.deliveries[target] = result
        accepted.deliveries.move_to_end(target)
        inputs.move_to_end(message.delivery_key)
        while len(inputs) > 1000:
            inputs.popitem(last=False)
        return result

    async def _start(self, control: TaskControl, snapshot: TaskSnapshot) -> TaskControlResult:
        binding = control.binding
        if (control.space, control.task_id, control.owner_epoch) in self._revoked_epochs:
            return self._reject(control, ControlResultKind.STALE, "owner epoch is revoked")
        if binding is None:
            return self._reject(control, ControlResultKind.FAILED, "execution binding missing")
        pending_start = (
            snapshot.pending_start_control_id == control.control_id
            and snapshot.lifecycle is TaskLifecycle.RUNNING
            and (snapshot.dispatch_id, snapshot.attempt_id)
            == (binding.dispatch_id, binding.attempt_id)
            and snapshot.execution_epoch == control.owner_epoch
        )
        if (
            snapshot.lifecycle not in (TaskLifecycle.READY, TaskLifecycle.PAUSED)
            and not pending_start
        ):
            return self._reject(control, ControlResultKind.STALE, "task is not startable")
        active_for_epoch = self._active_attempts.get((control.space, control.task_id), {})
        target = (control.owner_epoch, binding.dispatch_id, binding.attempt_id)
        identity = (control.space, control.task_id, *target)
        other_active = any(item != target or not pending_start for item in active_for_epoch)
        if (
            other_active
            or identity in self._locally_started
            or identity in self._confirmed_stopped
            or any(
                item[:2] == (control.space, control.task_id)
                for item in self._unresolved_revocations
            )
        ):
            return self._reject(
                control, ControlResultKind.UNKNOWN, "prior execution attempt is not reconciled"
            )
        if binding.dispatch_id != binding.envelope.dispatch_id:
            return self._reject(control, ControlResultKind.FAILED, "dispatch binding mismatch")
        # Once launch is attempted, a backend exception cannot prove no process was created.
        # Keep this fence until the attempt is explicitly reconciled as stopped.
        self._locally_started.add(identity)
        try:
            await self._execution.start(binding)
        except Exception as exc:
            return self._reject(
                control, ControlResultKind.FAILED, f"execution start failed: {type(exc).__name__}"
            )
        self._forget_confirmed_attempts(control.space, control.task_id, control.owner_epoch)
        self._active_attempts.setdefault((control.space, control.task_id), {})[
            (control.owner_epoch, binding.dispatch_id, binding.attempt_id)
        ] = None
        self._confirmed_stopped.discard(
            (
                control.space,
                control.task_id,
                control.owner_epoch,
                binding.dispatch_id,
                binding.attempt_id,
            )
        )
        return TaskControlResult(
            control.control_id,
            ControlResultKind.APPLIED,
            control.task_id,
            control.owner_epoch,
            dispatch_id=binding.dispatch_id,
            attempt_id=binding.attempt_id,
        )

    async def _pause(self, control: TaskControl, snapshot: TaskSnapshot) -> TaskControlResult:
        request = self._attempt_request(control)
        if request is None:
            return self._reject(control, ControlResultKind.FAILED, "attempt binding missing")
        if snapshot.lifecycle not in (
            TaskLifecycle.RUNNING,
            TaskLifecycle.WAITING,
            TaskLifecycle.PAUSING,
        ):
            return self._reject(control, ControlResultKind.STALE, "task is not running")
        if (snapshot.dispatch_id, snapshot.attempt_id) != (
            request.dispatch_id,
            request.attempt_id,
        ) or snapshot.execution_epoch != control.owner_epoch:
            return self._reject(control, ControlResultKind.STALE, "attempt binding mismatch")
        attempt_key = (
            control.space,
            control.task_id,
            control.owner_epoch,
            request.dispatch_id,
            request.attempt_id,
        )
        self._stopping_attempts.add(attempt_key)
        self._stop_in_flight.add(attempt_key)
        try:
            confirmation = await confirm_stop(
                self._execution,
                request,
                timeout=self._stop_timeout,
                inspection_interval=self._stop_inspection_interval,
                max_inspections=self._stop_max_inspections,
                sleep=self._sleep,
                profiler=self._profiler,
            )
        finally:
            self._stop_in_flight.discard(attempt_key)
        if not confirmation.confirmed and attempt_key in self._confirmed_stopped:
            confirmation = StopConfirmation(request, ExecutionState.STOPPED)
        kind = _stop_result_kind(confirmation)
        if confirmation.confirmed:
            self._locally_started.discard(attempt_key)
            self._stopping_attempts.discard(attempt_key)
            self._active_attempts.get((control.space, control.task_id), {}).pop(
                (control.owner_epoch, request.dispatch_id, request.attempt_id), None
            )
            self._confirmed_stopped.add(attempt_key)
        else:
            latest = self._snapshots.get((control.space, control.task_id))
            if (
                latest is not None
                and latest.task_revision > control.task_revision
                and latest.lifecycle in (TaskLifecycle.RUNNING, TaskLifecycle.WAITING)
                and (latest.dispatch_id, latest.attempt_id)
                == (request.dispatch_id, request.attempt_id)
                and latest.execution_epoch == control.owner_epoch
            ):
                self._stopping_attempts.discard(attempt_key)
        return TaskControlResult(
            control.control_id,
            kind,
            control.task_id,
            control.owner_epoch,
            dispatch_id=request.dispatch_id,
            attempt_id=request.attempt_id,
            stop_confirmation=confirmation,
            reason=confirmation.reason,
        )

    async def _revoke(self, control: TaskControl, snapshot: TaskSnapshot) -> TaskControlResult:
        """Fence the local epoch; an active run remains unknown unless stop is confirmed."""
        if control.target_dispatch_id is not None or control.target_attempt_id is not None:
            return self._reject(control, ControlResultKind.FAILED, "revoke is task-scoped")
        self._revoked_epochs.add((control.space, control.task_id, control.owner_epoch))
        task_key = (control.space, control.task_id)
        self._reconciling.add(task_key)
        dispositions: dict[tuple[int, str, str], AttemptStopDisposition] = {}
        processed: set[tuple[int, str, str]] = set()
        try:
            while True:
                pending = self._deferred_snapshots.pop(task_key, None)
                if pending is not None:
                    self._apply_snapshot_now(pending)
                current = self._snapshots.get(task_key, snapshot)
                targets = set(self._active_attempts.get(task_key, {}))
                targets.update(
                    (epoch, dispatch_id, attempt_id)
                    for space, task, epoch, dispatch_id, attempt_id in self._confirmed_stopped
                    if (space, task) == task_key
                )
                if current.dispatch_id is not None and current.attempt_id is not None:
                    targets.add(
                        (
                            current.execution_epoch,
                            current.dispatch_id,
                            current.attempt_id,
                        )
                    )
                targets.update(
                    (reference.owner_epoch, reference.dispatch_id, reference.attempt_id)
                    for reference in current.attempt_references
                )
                fenced = sorted(
                    target
                    for target in targets
                    if target[0] == control.owner_epoch and target not in processed
                )
                if not fenced:
                    break
                for epoch, dispatch_id, attempt_id in fenced:
                    identity = (control.space, control.task_id, epoch, dispatch_id, attempt_id)
                    request = StopRequest(control.control_id, dispatch_id, attempt_id)
                    if identity in self._confirmed_stopped:
                        confirmation = StopConfirmation(request, ExecutionState.STOPPED)
                    else:
                        self._stopping_attempts.add(identity)
                        self._stop_in_flight.add(identity)
                        try:
                            confirmation = await confirm_stop(
                                self._execution,
                                request,
                                timeout=self._stop_timeout,
                                inspection_interval=self._stop_inspection_interval,
                                max_inspections=self._stop_max_inspections,
                                sleep=self._sleep,
                                profiler=self._profiler,
                            )
                        finally:
                            self._stop_in_flight.discard(identity)
                        if not confirmation.confirmed and identity in self._confirmed_stopped:
                            confirmation = StopConfirmation(request, ExecutionState.STOPPED)
                    processed.add((epoch, dispatch_id, attempt_id))
                    dispositions[(epoch, dispatch_id, attempt_id)] = AttemptStopDisposition(
                        epoch, dispatch_id, attempt_id, confirmation
                    )
                    if confirmation.confirmed:
                        self._locally_started.discard(identity)
                        self._stopping_attempts.discard(identity)
                        self._active_attempts.get(task_key, {}).pop(
                            (epoch, dispatch_id, attempt_id), None
                        )
                        self._confirmed_stopped.add(identity)
            confirmations = tuple(
                item.confirmation
                for _, item in sorted(dispositions.items(), key=lambda pair: pair[0])
            )
        finally:
            self._reconciling.discard(task_key)
            pending = self._deferred_snapshots.pop(task_key, None)
            if pending is not None:
                self._apply_snapshot_now(pending)

        if not confirmations:
            self._unresolved_revocations.add((control.space, control.task_id, control.owner_epoch))
            return TaskControlResult(
                control.control_id,
                ControlResultKind.UNKNOWN,
                control.task_id,
                control.owner_epoch,
                reason="fenced epoch attempts unavailable for reconciliation",
            )
        if all(item.confirmed for item in confirmations):
            kind = ControlResultKind.STOPPED
            self._unresolved_revocations.discard(
                (control.space, control.task_id, control.owner_epoch)
            )
            self._forget_confirmed_attempts(control.space, control.task_id, control.owner_epoch)
        elif any(
            _stop_result_kind(item) is ControlResultKind.UNSUPPORTED for item in confirmations
        ):
            kind = ControlResultKind.UNSUPPORTED
        elif any(_stop_result_kind(item) is ControlResultKind.FAILED for item in confirmations):
            kind = ControlResultKind.FAILED
        else:
            kind = ControlResultKind.UNKNOWN
        if kind is not ControlResultKind.STOPPED:
            self._unresolved_revocations.add((control.space, control.task_id, control.owner_epoch))
        return TaskControlResult(
            control.control_id,
            kind,
            control.task_id,
            control.owner_epoch,
            attempt_dispositions=tuple(
                item for _, item in sorted(dispositions.items(), key=lambda pair: pair[0])
            ),
            reason=(
                None
                if kind is ControlResultKind.STOPPED
                else "one or more attempts remain unconfirmed"
            ),
        )

    def _attempt_request(self, control: TaskControl) -> StopRequest | None:
        if control.target_dispatch_id is None or control.target_attempt_id is None:
            return None
        return StopRequest(
            control.control_id, control.target_dispatch_id, control.target_attempt_id
        )

    def _reject(
        self, control: TaskControl, kind: ControlResultKind, reason: str
    ) -> TaskControlResult:
        return TaskControlResult(
            control.control_id,
            kind,
            control.task_id,
            control.owner_epoch,
            dispatch_id=control.target_dispatch_id,
            attempt_id=control.target_attempt_id,
            reason=reason,
        )

    async def _finish(
        self, key: tuple[str, str], control: TaskControl, result: TaskControlResult
    ) -> TaskControlResult:
        if not _retryable_control_result(control, result):
            self._remember(key, control, result)
        await self._report(result)
        return result

    def _remember(
        self, key: tuple[str, str], control: TaskControl, result: TaskControlResult
    ) -> None:
        handled = self._handled.setdefault(key, OrderedDict())
        handled[result.control_id] = _CachedControl(control, result)
        handled.move_to_end(result.control_id)
        while len(handled) > 256:
            handled.popitem(last=False)

    def _forget_confirmed_attempts(self, space: str, task_id: str, epoch: int) -> None:
        """Retain stopped attempt identities only until the next attempt or epoch revoke."""
        for identity in tuple(self._confirmed_stopped):
            if identity[:3] == (space, task_id, epoch):
                self._confirmed_stopped.discard(identity)


def _stop_result_kind(confirmation: StopConfirmation) -> ControlResultKind:
    """Map a local stop observation to a truthful Host/Core result proposal."""
    if confirmation.confirmed:
        return ControlResultKind.STOPPED
    if confirmation.reason == "stop unsupported":
        return ControlResultKind.UNSUPPORTED
    if confirmation.reason == "stop failed":
        return ControlResultKind.FAILED
    if confirmation.reason == "stale stop acknowledgement":
        return ControlResultKind.STALE
    return ControlResultKind.UNKNOWN


def _retryable_control_result(control: TaskControl, result: TaskControlResult) -> bool:
    """Missing or behind snapshots and uncertain outcomes must be re-evaluated on redelivery."""
    if result.kind is ControlResultKind.UNKNOWN:
        return True
    return result.kind is ControlResultKind.STALE and result.reason in {
        "snapshot is behind control owner epoch",
        "snapshot has not advanced to revoke epoch",
        "snapshot is behind control revision",
    }


def _input_body(message: TaskInput) -> tuple[str, str, int, str, str]:
    """Fields that must remain identical when Core reassigns an input to a new attempt."""
    return (
        message.task_id,
        message.event_id,
        message.ledger_sequence,
        message.input_kind,
        message.content_ref,
    )


def _snapshot_metadata(snapshot: TaskSnapshot) -> tuple[object, ...]:
    """Fields that must remain stable while same-revision attempt evidence is added."""
    return (
        snapshot.space,
        snapshot.task_id,
        snapshot.task_revision,
        snapshot.owner_epoch,
        snapshot.lifecycle,
        snapshot.dispatch_id,
        snapshot.attempt_id,
        snapshot.last_applied_control_id,
        snapshot.can_inject,
        snapshot.attempt_owner_epoch,
    )


def _with_merged_attempts(current: TaskSnapshot, incoming: TaskSnapshot) -> TaskSnapshot:
    """Merge monotonic recovery evidence from snapshots at the same committed revision."""
    attempts = tuple(dict.fromkeys((*current.retained_attempts, *incoming.retained_attempts)))
    return replace(incoming, retained_attempts=attempts)
