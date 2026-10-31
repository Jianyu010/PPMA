"""The Core side of the missions message seam (handoff doc §16, ADR-0044).

One inbound message is one ``handle``: Core authorizes it against the committed task record,
applies only the change that message is entitled to, and records the durable receipt in the SAME
mission commit as the state it changed (§12.2). A resend is therefore answered from what was
committed, never from what was attempted, so a crash between "state changed" and "sender told"
cannot duplicate the effect and cannot lose it either.

Three rules shape every handler:

* The receipt is not the effect. ``delivered`` never means processed, and a Mission's claim that
  an input was processed is not evidence: only a phase the record itself can support advances an
  input, so an ACK alone leaves the obligation standing (§15, case I08).
* A status message is telemetry. ``execution.status`` and ``mission.report`` update what was
  observed and what the sender claims; neither commits a belief, an entry or a decision, because
  a status line is not a new fact and must never become one (§16, case I04).
* Nothing here calls a model or waits on an engine. The model-free types are handled while every
  engine is offline, so a legal stop confirmation still commits at that moment (§21.7 I06/I10).

Route grants are decided by the deterministic subset proof in
:mod:`ppma.core.mission_control.scope`; this module only records the verdict it reached and never
compares revisions or sequences lexically.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol

from ppma.common.mission_protocol import (
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    DecisionRequestPayload,
    ExecutionCondition,
    ExecutionStatusPayload,
    InputPhase,
    InputProgressPayload,
    MissionErrorCode,
    MissionReportPayload,
    MissionToCore,
    RetainedAttempt,
    RouteOperation,
    RouteRequestPayload,
    RouteState,
    RouteSummary,
    ScopeSummary,
    SnapshotRead,
    SnapshotReadStatus,
    SubmitReceipt,
    SubmitStatus,
    TaskLifecycle,
    TaskSnapshot,
    body_digest,
    error_of,
    rejected_submit,
)
from ppma.core.commander.wakes import wake_key
from ppma.core.commit import Applied, MissionCommitted
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind, Delta, StaleDecision
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.mission_control import dependencies, inputs, keys, lifecycle, scope
from ppma.core.mission_control.inputs import PhaseStep
from ppma.core.mission_control.lifecycle import LifecycleAction
from ppma.core.mission_control.models import (
    ControlState,
    DecisionStatus,
    DependencyState,
    MissionAttempt,
    MissionControl,
    MissionDecisionRequest,
    MissionDependency,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionReceipt,
    MissionRecord,
    MissionResourceLock,
    MissionRoute,
    MissionScope,
    MissionTask,
    OutboxKind,
    key_of,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.core.triggers import MissionMessageTrigger
from ppma.storage.ports.read import StateReader

__all__ = ["MissionCommitter", "MissionMessages", "RefEvidenceReader", "sender_key"]

SENDER_PREFIX = "task:"
"""What a message's sender key starts with: one task may only ever speak for itself."""

TRIGGER = "mission.message"
"""The provenance trigger of every commit this handler makes."""

BASIS = ("handoff-2026-10-22 §16",)
"""The document these decisions implement, recorded as each commit's basis."""

_ATTEMPTS = 3
"""How many times one message is re-decided after a lost CAS before the conflict is raised."""

_TERMINAL_RESULTS = frozenset(
    {
        ControlResultValue.STOPPED,
        ControlResultValue.FAILED,
        ControlResultValue.UNSUPPORTED,
    }
)
"""Control results that end an attempt's pursuit; ``unknown`` and ``applied`` do not."""


def _proves_the_stop(
    control: MissionControl, message: MissionToCore, payload: ControlResultPayload
) -> bool:
    """Whether one result, by itself, proves the stop it claims for every attempt it answers.

    The aggregate ``result`` is a claim; the dispositions are the evidence. Reopening a resolved
    control needs the evidence: a result that names only some of the control's targets, or marks
    one of them ``unknown``/``failed``, is weaker than what the record already holds (§6.1, F2).
    """
    if payload.result is not ControlResultValue.STOPPED:
        return False
    if any(item.disposition is not ControlResultValue.STOPPED for item in payload.attempts):
        return False
    answered = {item.attempt_id for item in payload.attempts}
    if message.attempt_id is not None:
        answered.add(message.attempt_id)
    targets = _targets(control)
    if targets:
        return targets <= answered
    # A task-wide control names no attempt, so any proven stop answers it; with nothing proven
    # there is no evidence to reopen it on.
    return bool(answered) or payload.task_scoped


def _targets(control: MissionControl) -> frozenset[str]:
    """The attempt ids a control names, so a result cannot answer for a different one.

    A task-wide control (a pending stop sweep) names no attempt and may be answered for
    any attempt of its own task; one that names attempts is answered by those alone (§13.2).
    """
    shallower = {control.attempt_id} if control.attempt_id is not None else set()
    return frozenset(shallower | set(control.target_attempts))


_ENDED_EXECUTIONS: frozenset[ExecutionCondition] = frozenset(
    {ExecutionCondition.STOPPED, ExecutionCondition.FAILED}
)
"""Execution conditions an attempt does not come back from; a later status may only restate one."""


def _stops_what_the_task_runs(
    task: MissionTask, answered: Mapping[str, ControlResultValue]
) -> bool:
    """Whether a confirmed stop covers the execution the task is bound to now.

    A result can end an attempt the task has since replaced: a pause confirmed late, or a stop
    reported after a resume bound a new pair. Applying that step to the task would rewrite the
    lifecycle of work that is still running — ``stop_confirmed`` on a running task is an
    *unexpected* death, so a late confirmation would fail a task that has just been resumed. The
    task only moves when the stop is about what it runs now, or when it is bound to nothing yet
    (§13.2).
    """
    if task.binding is None:
        return True
    return answered.get(task.binding.attempt_id) is ControlResultValue.STOPPED


def _unique(ids: Sequence[str]) -> bool:
    """Whether a sender's list names each record once.

    Every record a message reaches is written under its own canonical key, so naming one record
    twice would make the commit write one key twice — which the commit layer refuses outright,
    after the awaits that decided the writes. The message is answered instead of faulting the lane.
    """
    return len(set(ids)) == len(ids)


def _route_expiry(
    granted: datetime | None,
    requested: datetime | None,
) -> datetime | None:
    """The expiry a committed route may carry: never later than the grant's own (§10.1).

    An install that names no expiry under a bounded grant inherits that bound, so a subscription
    can never outlive the authorization that created it. When the grant states no expiry, the
    route keeps whatever the request asked for (still possibly none).
    """
    if granted is None:
        return requested
    if requested is None:
        return granted
    return min(requested, granted)


_RESULT_STATES = {
    ControlResultValue.STOPPED: ControlState.STOPPED,
    ControlResultValue.APPLIED: ControlState.APPLIED,
    ControlResultValue.UNSUPPORTED: ControlState.UNSUPPORTED,
    ControlResultValue.FAILED: ControlState.FAILED,
    ControlResultValue.UNKNOWN: ControlState.UNKNOWN,
}
"""How a reported result maps onto the committed control's own progress (§13.2)."""


def sender_key(task_id: str) -> str:
    """The receipt namespace one task owns; a message may never be answered across tasks."""
    return f"{SENDER_PREFIX}{task_id}"


class RefEvidenceReader(Protocol):
    """What Core can actually verify about a ``requires_commits`` reference (§16).

    A dependency may only be satisfied by an observed fact, so the reader returns evidence rather
    than a verdict: this module owns the ordering rules, the reader owns the lookup.
    """

    async def evidence(self, space: str, ref: dependencies.CommitRef) -> dependencies.RefEvidence:
        """What ``space`` holds for ``ref``; never raises for an absent reference."""
        ...


class MissionCommitter(Protocol):
    """The one mission commit path (``ppma.core.commit.Committer``, handoff §12.2)."""

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = ...,
        basis: Sequence[str] = ...,
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        """Publish one authorized mission mutation, all-or-nothing."""
        ...


@dataclass(frozen=True, slots=True)
class _Outcome:
    """What one handler asks the commit to publish, and the receipt the sender reads back."""

    receipt: SubmitReceipt
    records: tuple[MissionRecord, ...] = ()
    intents: tuple[MissionOutbox, ...] = ()
    extra: tuple[MissionWrite, ...] = ()
    deletes: tuple[str, ...] = ()
    boundary_routes: tuple[str, ...] = ()
    """Routes whose ``start_sequence`` only the storage capability may fix inside the commit."""


def _outcome(
    message: MissionToCore,
    status: SubmitStatus,
    *,
    records: Sequence[MissionRecord] = (),
    intents: Sequence[MissionOutbox] = (),
    extra: Sequence[MissionWrite] = (),
    deletes: Sequence[str] = (),
    boundary_routes: Sequence[str] = (),
    task: MissionTask | None = None,
) -> _Outcome:
    """An accepted receipt over the records it authorizes, in one commit."""
    return _Outcome(
        receipt=SubmitReceipt(
            message_id=message.message_id,
            status=status,
            task_revision=task.task_revision if task is not None else None,
            owner_epoch=task.owner_epoch if task is not None else None,
        ),
        records=tuple(records),
        intents=tuple(intents),
        extra=tuple(extra),
        deletes=tuple(deletes),
        boundary_routes=tuple(boundary_routes),
    )


def _refused(message: MissionToCore, code: MissionErrorCode, explanation: str) -> _Outcome:
    """A terminal refusal: the message is answered, and nothing it asked for is recorded."""
    return _Outcome(receipt=rejected_submit(message.message_id, error_of(code, explanation)))


def _handled(version: int, decision_id: str, rationale: str) -> Handled:
    """The outcome of one mechanical message step: a NOOP decision over what was committed."""
    return Handled(
        decision=ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.NOOP,
            rationale=rationale,
            basis=(),
        ),
        applied=Applied(version=version, commands=(), events=()),
    )


class MissionMessages:
    """Handle one inbound mission message, and answer the two reads a Mission may make.

    ``committer`` is the Core's commit seam (``commit_mission``, handoff §12.2). ``evidence`` is
    optional: without it a ``requires_commits`` reference stays pending, because this module will
    not invent a fact it cannot observe.
    """

    def __init__(
        self,
        committer: MissionCommitter,
        state: StateReader,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
        evidence: RefEvidenceReader | None = None,
    ) -> None:
        self._seam = _seam(committer)
        self._state = state
        self._ids = ids
        self._clock = clock
        self._evidence = evidence
        self._locks: dict[str, asyncio.Lock] = {}

    # ---------------------------------------------------------------- the seam

    async def handle(self, trigger: MissionMessageTrigger) -> Handled:
        """Handle one delivered message, serialized per space so two never race a receipt."""
        async with self._lock(trigger.space):
            return await self._handle(trigger.space, trigger.message)

    async def get_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """The authorized committed view of one task (§5), or a structured refusal.

        ``min_revision`` is a floor, never a filter: a task older than the floor is reported
        ``not_ready`` rather than answered with the older view it happens to have.
        """
        version = await self._state.version(space)
        task = await self._task(space, task_id)
        if task is None:
            return SnapshotRead(
                status=SnapshotReadStatus.NOT_FOUND,
                error=error_of(
                    MissionErrorCode.TASK_NOT_FOUND, f"no committed task {task_id} in {space}"
                ),
            )
        if min_revision is not None and task.task_revision < min_revision:
            return SnapshotRead(
                status=SnapshotReadStatus.NOT_READY,
                error=error_of(
                    MissionErrorCode.NOT_READY,
                    f"task {task_id} is at revision {task.task_revision}, below {min_revision}",
                ),
            )
        records = await self._records(space)
        if await self._state.version(space) != version:
            return SnapshotRead(
                status=SnapshotReadStatus.NOT_READY,
                error=error_of(MissionErrorCode.NOT_READY, "task changed while reading snapshot"),
            )
        try:
            snapshot = self._snapshot(space, task, records)
        except ValueError:
            return SnapshotRead(
                status=SnapshotReadStatus.NOT_READY,
                error=error_of(
                    MissionErrorCode.NOT_READY, "snapshot exceeds reconciliation bounds"
                ),
            )
        return SnapshotRead(status=SnapshotReadStatus.READY, snapshot=snapshot)

    async def receipt(
        self, space: str, message_id: str, *, sender_key: str, body_hash: str | None = None
    ) -> SubmitReceipt | None:
        """The receipt already committed for ``message_id``, if this sender was answered.

        ``body_hash`` is the digest of the message asking. The first answer to an id is final, so
        an id asked again with different content is answered here as ``idempotency_conflict``: the
        committed receipt is the authority, and a conflict is never allowed to replace it (§9.1,
        §21 P06). Nothing is committed to answer it, so the stored record stays exactly as it was.
        """
        record = await self._receipt(space, sender_key, message_id)
        if record is None:
            return None
        if body_hash is not None and body_hash != record.body_hash:
            return rejected_submit(
                message_id,
                error_of(
                    MissionErrorCode.IDEMPOTENCY_CONFLICT,
                    f"message {message_id} was already answered with different content",
                ),
            )
        return record.receipt

    # ---------------------------------------------------------------- handling

    async def _handle(self, space: str, message: MissionToCore) -> Handled:
        """Decide, then publish, re-deciding if the space moved under the commit."""
        for attempt in range(_ATTEMPTS):
            version = await self._state.version(space)
            outcome = await self._decide(space, message)
            if outcome is None:
                return await self._repeat(space, message)
            try:
                return await self._publish(space, message, outcome, version=version)
            except StaleDecision:
                if attempt == _ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable: the retry loop always returns or raises")

    async def _decide(self, space: str, message: MissionToCore) -> _Outcome | None:
        """The outcome this message is entitled to, or ``None`` when it was already answered."""
        recorded = await self._receipt(space, sender_key(message.task_id), message.message_id)
        if recorded is not None:
            # The first committed receipt is authoritative (§6 ordering, §12.1 idempotency): a
            # resend with the same content is a duplicate, and one with different content is a
            # conflict that must not silently replace it.
            return None
        task = await self._task(space, message.task_id)
        if task is None:
            return _refused(
                message,
                MissionErrorCode.TASK_NOT_FOUND,
                f"no committed task {message.task_id} in {space}",
            )
        payload = message.payload
        if isinstance(payload, ExecutionStatusPayload):
            return await self._on_status(space, task, message, payload)
        if isinstance(payload, ControlResultPayload):
            return await self._on_control(space, task, message, payload)
        if isinstance(payload, InputProgressPayload):
            return await self._on_input(space, task, message, payload)
        if isinstance(payload, RouteRequestPayload):
            return await self._on_route(space, task, message, payload)
        if isinstance(payload, MissionReportPayload):
            return await self._on_report(space, task, message, payload)
        if isinstance(payload, DecisionRequestPayload):
            return await self._on_decision_request(space, task, message, payload)
        return _refused(
            message, MissionErrorCode.UNKNOWN_TYPE, f"unsupported payload {message.type!r}"
        )

    async def _publish(
        self, space: str, message: MissionToCore, outcome: _Outcome, *, version: int
    ) -> Handled:
        """Commit the change and its receipt together, then report only what was committed."""
        decision_id = self._ids()
        receipt = MissionReceipt(
            sender_key=sender_key(message.task_id),
            message_id=message.message_id,
            payload_type=message.type,
            body_hash=body_digest(message),
            receipt=outcome.receipt,
            error=outcome.receipt.error,
            recorded_at=self._clock(),
        )
        committed = await self._seam.commit_mission(
            space,
            MissionCommit(
                records=outcome.records,
                intents=outcome.intents,
                receipt=receipt,
                extra=outcome.extra,
                deletes=outcome.deletes,
                boundary_routes=outcome.boundary_routes,
            ),
            trigger=TRIGGER,
            basis=BASIS,
            decision_id=decision_id,
            expected_version=version,
        )
        handled = _handled(
            committed.version,
            decision_id,
            f"mission {message.type} handled: {outcome.receipt.status.value}",
        )
        return replace(
            handled,
            decision=replace(
                handled.decision,
                deltas=tuple(Delta(item.key, item.value) for item in outcome.extra),
                kind=DecisionKind.UPDATE_STATE if outcome.extra else DecisionKind.NOOP,
            ),
        )

    async def _repeat(self, space: str, message: MissionToCore) -> Handled:
        """Answer a resend from the receipt already committed, without a second commit."""
        return _handled(
            await self._state.version(space),
            self._ids(),
            f"mission {message.type} already answered from its committed receipt",
        )

    # ---------------------------------------------------------------- handlers

    async def _on_status(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: ExecutionStatusPayload,
    ) -> _Outcome:
        """Record an observed execution condition; never a belief and never a new fact (I04)."""
        if message.attempt_id is None:
            return _refused(
                message,
                MissionErrorCode.INVALID_MESSAGE,
                "execution.status requires the dispatch/attempt pair",
            )
        attempt = await self._attempt(space, message.attempt_id)
        if attempt is None:
            return _refused(
                message,
                MissionErrorCode.EXECUTION_UNKNOWN,
                f"no committed attempt {message.attempt_id}",
            )
        # An attempt belongs to one task and ran under one dispatch: a status filed under another
        # task's sender namespace cannot address it, and one that names a different dispatch is
        # telemetry about an execution this attempt never was (§13.2). Neither refusal confirms
        # that the attempt exists.
        if attempt.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                f"no committed attempt {message.attempt_id} for task {task.task_id}",
            )
        if message.dispatch_id != attempt.dispatch_id:
            return _refused(
                message,
                MissionErrorCode.STALE_ATTEMPT,
                f"attempt {attempt.attempt_id} ran under dispatch {attempt.dispatch_id}, "
                f"not {message.dispatch_id}",
            )
        if attempt.owner_epoch != message.owner_epoch:
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                f"attempt {attempt.attempt_id} belongs to epoch {attempt.owner_epoch}",
            )
        if payload.status_sequence < attempt.status_sequence:
            return _refused(
                message,
                MissionErrorCode.STALE_ATTEMPT,
                f"status sequence {payload.status_sequence} is below the recorded "
                f"{attempt.status_sequence}",
            )
        if attempt.condition in _ENDED_EXECUTIONS and payload.status is not attempt.condition:
            # An attempt that stopped or failed does not come back: a status that arrives later
            # is about a process that is already gone. Applying it would move the attempt back to
            # ``running`` and, because a paused task's resume is held until its bound attempt is
            # known to be over, silently block that resume forever (§13.2 L02).
            return _refused(
                message,
                MissionErrorCode.STALE_ATTEMPT,
                f"attempt {attempt.attempt_id} already ended {attempt.condition.value}",
            )
        now = self._clock()
        records: list[MissionRecord] = [
            attempt.model_copy(
                update={
                    "condition": payload.status,
                    "status_sequence": payload.status_sequence,
                    "liveness_at": message.occurred_at,
                    "expected_resources": payload.observed_resources,
                }
            )
        ]
        if task.binding is not None and task.binding.attempt_id == attempt.attempt_id:
            if lifecycle.terminal(task.lifecycle) and payload.status not in _ENDED_EXECUTIONS:
                # A status is evidence about an execution, never a transition (§13.2, #1519).
                # A line that would make a settled task live again is dropped; one that proves
                # the execution ended still records itself, because that proof is what settles
                # the task's lock record and recovery's view of a revoked task.
                return _outcome(message, SubmitStatus.COMMITTED, records=records, task=task)
            records.append(
                task.model_copy(
                    update={
                        "execution": payload.status,
                        "binding": task.binding.model_copy(
                            update={
                                "status": payload.status,
                                "status_sequence": payload.status_sequence,
                                "liveness_at": message.occurred_at,
                            }
                        ),
                        "updated_at": now,
                    }
                )
            )
        return _outcome(message, SubmitStatus.COMMITTED, records=records, task=task)

    async def _on_control(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: ControlResultPayload,
    ) -> _Outcome:
        """Record a control's result, honouring a fenced epoch and never a fabricated stop."""
        control = await self._control(space, payload.control_message_id)
        if control is None:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                f"no committed control {payload.control_message_id}",
            )
        # A control belongs to the task that committed it: answering another task's control would
        # apply its operation to this sender while marking that control resolved without the task
        # it targeted ever seeing the effect, so the record's own task is the fence (§13.2).
        if control.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                f"no committed control {payload.control_message_id} for task {task.task_id}",
            )
        # A result echoes the epoch the control fenced, never the one the owner moved on to
        # (§6.1, ADR-0044): accepting the new epoch would let a result about the execution that
        # replaced the old attempt confirm a stop of that attempt, which is the one thing a
        # revoke must never relabel. ``target_epoch`` is that fenced epoch for every operation.
        if message.owner_epoch != control.target_epoch:
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                f"control {control.control_id} targets epoch {control.target_epoch}, "
                f"not {message.owner_epoch}",
            )
        # A control answers once: a second result would regress the state it already reached and
        # rewrite the dispositions it resolved on, leaving the record claiming an answer the task
        # never gave (§6.1, #1152). The one exception is an ``unknown`` left open for missing
        # evidence: a later result that *proves* the stop may still settle it. The proof is
        # checked, not asserted — the aggregate ``result`` is the sender's word, so a follow-up
        # that covers part of the targets, or calls one of them ``unknown``, would replace a
        # proven record with a weaker one while an attempt still reads stopped (F2). A stop of an
        # attempt no control named belongs on that attempt, not on a control that is done.
        if control.state.resolved and not (
            control.state is ControlState.UNKNOWN and _proves_the_stop(control, message, payload)
        ):
            # An ``unknown`` control is retried until its inspections are used up
            # (``transport_plan``), and every retry is another look that still proves nothing —
            # whichever shape it takes. Count it as one: refusing it recorded no progress, so the
            # send intent stayed pending and the same control was re-delivered forever (#1939).
            if (
                control.state is ControlState.UNKNOWN
                and control.inspects < inputs.MAX_INSPECTS
                and await self._inspection(space, task, message, control, payload)
            ):
                return _outcome(
                    message,
                    SubmitStatus.COMMITTED,
                    records=(
                        control.model_copy(
                            update={
                                "inspects": control.inspects + 1,
                                "updated_at": self._clock(),
                            }
                        ),
                    ),
                    task=task,
                )
            return _refused(
                message,
                MissionErrorCode.INVALID_MESSAGE,
                f"control {control.control_id} already ended {control.state.value}",
            )
        now = self._clock()
        records: list[MissionRecord] = []
        targets = _targets(control)
        if payload.task_scoped and control.operation is not ControlOperation.REVOKE:
            return _refused(
                message,
                MissionErrorCode.INVALID_MESSAGE,
                "task-scoped results only answer revocation",
            )
        answered: dict[str, ControlResultValue] = {}
        if not _unique([disposition.attempt_id for disposition in payload.attempts]):
            return _refused(
                message, MissionErrorCode.INVALID_MESSAGE, "two results for one attempt"
            )
        if not payload.attempts and not payload.task_scoped:
            # The wire format lets an execution-scoped result name its attempt once, in the
            # envelope pair, with no dispositions. It is then a result about that attempt and must
            # be recorded on it: marking the control stopped while its attempt still reads
            # ``running`` would leave the two records disagreeing, and recovery would hold the
            # task as "execution not confirmed unable to continue" forever (§13.2 L02).
            refused, scoped = await self._scoped_result(space, task, message, payload, targets, now)
            if refused is not None:
                return refused
            if scoped is not None:
                records.append(scoped)
                answered[scoped.attempt_id] = payload.result
        for disposition in payload.attempts:
            attempt = await self._attempt(space, disposition.attempt_id)
            if attempt is None:
                return _refused(
                    message,
                    MissionErrorCode.EXECUTION_UNKNOWN,
                    f"no committed attempt {disposition.attempt_id}",
                )
            # An attempt belongs to one task: a result filed under another task's sender
            # namespace cannot address it, and the refusal does not confirm it exists.
            if attempt.task_id != task.task_id:
                return _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    f"no committed attempt {disposition.attempt_id} for task {task.task_id}",
                )
            # The result must describe the execution the attempt actually ran as (§13.2).
            if disposition.dispatch_id != attempt.dispatch_id:
                return _refused(
                    message,
                    MissionErrorCode.STALE_ATTEMPT,
                    f"attempt {attempt.attempt_id} ran under dispatch {attempt.dispatch_id}, "
                    f"not {disposition.dispatch_id}",
                )
            # A control that named its attempts is answered by those, not by whichever
            # attempts the sender chooses to report on instead.
            if targets and attempt.attempt_id not in targets:
                return _refused(
                    message,
                    MissionErrorCode.STALE_ATTEMPT,
                    f"control {control.control_id} does not target attempt {attempt.attempt_id}",
                )
            # The envelope's epoch only says which task the sender answered for; the attempt's
            # own epoch says which execution it is. A task-wide control names no attempt, so
            # without this check a disposition could confirm the stop of the execution that took
            # over after the fence and settle a pause or revoke on stale evidence (§6.1, F3).
            # ``_scoped_result`` already holds its single attempt to the same rule.
            if attempt.owner_epoch != control.target_epoch:
                return _refused(
                    message,
                    MissionErrorCode.STALE_OWNER,
                    f"attempt {attempt.attempt_id} ran in epoch {attempt.owner_epoch}, "
                    f"not the control's {control.target_epoch}",
                )
            # The pair was committed together with the control, so the control's fenced epoch is
            # the authority for its own attempt even after the task's owner moved (§13.2).
            stopped = disposition.disposition is ControlResultValue.STOPPED
            records.append(
                attempt.model_copy(
                    update={
                        "reconcile_result": disposition.disposition.value,
                        "condition": ExecutionCondition.STOPPED if stopped else attempt.condition,
                        "stop_confirmed_at": now if stopped else attempt.stop_confirmed_at,
                    }
                )
            )
            answered[attempt.attempt_id] = disposition.disposition
        # Only a control whose own targets were all answered terminally ends the task: a report
        # about other attempts can never confirm one that was never answered.
        terminal = bool(answered) and all(
            result in _TERMINAL_RESULTS for result in answered.values()
        )
        terminal = terminal and targets <= answered.keys()
        # ``applied`` says the control arrived, not that the effect happened, so only a real stop
        # confirmation records one; a timeout is never a stop (§13.2, case L03).
        result = payload.result
        stop_proven = terminal and all(
            value is ControlResultValue.STOPPED for value in answered.values()
        )
        if control.operation is ControlOperation.PAUSE and control.attempt_id is not None:
            # Pause addresses its committed pair; historical attempts in the task's epoch are
            # not new executions to stop. A failed disposition cannot prove this pair stopped.
            stop_proven = answered.get(control.attempt_id) is ControlResultValue.STOPPED
        if (
            control.operation in (ControlOperation.REVOKE, ControlOperation.PAUSE)
            and result is ControlResultValue.STOPPED
            and not stop_proven
        ):
            # The aggregate claim cannot resolve a revoke without evidence for every target.
            # Preserve any proven stops, but leave the control retryable for missing evidence.
            result = ControlResultValue.UNKNOWN
        confirmed = result is ControlResultValue.STOPPED
        records.append(
            control.model_copy(
                update={
                    "state": _RESULT_STATES[result],
                    "dispositions": payload.attempts,
                    "stop_deadline_at": None if confirmed else control.stop_deadline_at,
                    "blocked_reason": (
                        None
                        if confirmed or result is ControlResultValue.APPLIED
                        else f"control {control.control_id} ended {result.value}"
                    ),
                    "updated_at": now,
                    "inspects": control.inspects + (result is ControlResultValue.UNKNOWN),
                }
            )
        )
        releases: tuple[str, ...] = ()
        if (
            control.operation is ControlOperation.REVOKE
            and terminal
            and confirmed
            and all(value is ControlResultValue.STOPPED for value in answered.values())
        ):
            # A revoke is decided by the lifecycle module, never here: it is the one place that
            # knows a revoke retires the task's routes, releases the dead execution's locks and
            # must not overwrite a lifecycle that is already terminal (§13.2 L12). Committing
            # ``revoked`` by hand would turn a completed task into a revoked one and leave its
            # locks held; a refused step is answered as a refusal, not as an applied revoke.
            # A stop only belongs to the task's own execution when it covers what the task is
            # bound to: a result that ends an older attempt leaves whatever the binding runs now
            # untouched, and the task then revokes around an execution whose end is unproven.
            proven = _stops_what_the_task_runs(task, answered)
            step = lifecycle.next_step(
                task.lifecycle,
                ExecutionCondition.STOPPED if proven else task.execution,
                LifecycleAction.REVOKE,
            )
            if not step.accepted:
                return _refused(message, MissionErrorCode.NOT_READY, step.reason)
            applied = self._lifecycle_record(task, step, now=now)
            if applied is not None:
                records.append(applied)
            # What a revoked task must not own is a property of the resulting lifecycle, not of
            # this message: a revoke that arrives after the task already reads ``revoked`` still
            # has to leave no lock held and no route delivering, or the task would go on receiving
            # input nothing is left to act on (§13.2 L12). A step that did not move echoes the
            # task's own pair back, so ``step.lifecycle`` answers for both cases.
            unreconciled = any(
                isinstance(item, MissionAttempt)
                and item.task_id == task.task_id
                and item.live
                and answered.get(item.attempt_id) is not ControlResultValue.STOPPED
                for item in await self._records(space)
            )
            # Two different questions: whether the task may still deliver, and whether the dead
            # execution's lock may go. Revocation ends authorization, so a ``revoked`` task owns
            # no delivering route whatever its evidence — an execution that may still be live is
            # the last one that may deliver. The lock record stays until the step says the
            # execution ended and nothing is left unreconciled (#1519).
            if step.lifecycle is TaskLifecycle.REVOKED:
                records.extend(await self._retired_routes(space, task, now=now, cause="revoked"))
                if step.release_locks and not unreconciled:
                    releases = await self._held_locks(space, task)
        elif (
            control.operation is ControlOperation.PAUSE
            and confirmed
            and _stops_what_the_task_runs(task, answered)
        ):
            # A verified stop answers the pause (§13.2). ``pausing`` only ever becomes ``paused``
            # here, and ``paused`` is the one lifecycle a resume may start again from (§13.1), so
            # without this step a pause would be a dead end the task never leaves.
            step = lifecycle.next_step(
                task.lifecycle, task.execution, LifecycleAction.STOP_CONFIRMED
            )
            applied = self._lifecycle_record(task, step, now=now)
            if applied is not None:
                records.append(applied)
            if step.release_locks:
                releases = await self._held_locks(space, task)
        elif confirmed:
            records.append(task.model_copy(update={"updated_at": now}))
        return _outcome(
            message, SubmitStatus.COMMITTED, records=records, task=task, deletes=releases
        )

    async def _inspection(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        control: MissionControl,
        payload: ControlResultPayload,
    ) -> bool:
        """Whether a repeated result is a look at this control, and not an answer to another.

        The budget ``transport_plan`` spends buys retries of this control, so only a result that
        answers *this* control may spend it. What the answer *says* does not matter — a partial
        stop, an ``unknown``, or a scoped result naming no disposition all prove nothing on their
        own, and refusing every one of them is what kept the control in the retry loop (#1939).
        What it is *about* does: every attempt it names has to be one the control targets, named
        once, and it has to be the attempt the message says it is — this task's, at the control's
        epoch, under the dispatch that ran it. That is every fence the answer path applies; a
        result passing any fewer observes something else, and counting it would empty the budget
        and block the send intent without a single look at a target (F2, F5).

        A message the protocol reserves for revocation cannot spend a pause's budget either, or
        the shape would be accepted instead of surfaced (F6).
        """
        if payload.task_scoped and control.operation is not ControlOperation.REVOKE:
            return False
        dispositions = {item.attempt_id: item.dispatch_id for item in payload.attempts}
        if len(dispositions) != len(payload.attempts):
            return False
        named: dict[str, str | None] = dict(dispositions)
        if message.attempt_id is not None:
            named.setdefault(message.attempt_id, message.dispatch_id)
        if not named:
            # A revoke of the task as a whole names no attempt; there is nothing narrower than
            # the task itself to check the claim against.
            return payload.task_scoped
        targets = _targets(control)
        if targets and not set(named) <= targets:
            return False
        for attempt_id, dispatch_id in named.items():
            attempt = await self._attempt(space, attempt_id)
            if attempt is None or attempt.task_id != task.task_id:
                return False
            if attempt.owner_epoch != control.target_epoch:
                return False
            if dispatch_id is not None and dispatch_id != attempt.dispatch_id:
                return False
        return True

    def _lifecycle_record(
        self, task: MissionTask, step: lifecycle.LifecycleStep, *, now: datetime
    ) -> MissionTask | None:
        """The task record a lifecycle step produces, or ``None`` when it moved nothing."""
        execution = task.execution if step.execution is None else step.execution
        binding = task.binding
        if (
            not step.changed
            and execution is task.execution
            and (binding is None or binding.status is execution)
        ):
            return None
        if binding is not None and binding.status is not execution:
            # The binding mirrors the attempt the task runs now, so a step that settles the
            # execution settles the binding with it: leaving ``binding.status`` reading ``running``
            # on a paused task would have recovery treat a stopped execution as possibly live
            # (§13.1, §17).
            binding = binding.model_copy(update={"status": execution})
        return task.model_copy(
            update={
                "lifecycle": step.lifecycle,
                "execution": execution,
                "binding": binding,
                "updated_at": now,
            }
        )

    async def _scoped_result(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: ControlResultPayload,
        targets: frozenset[str],
        now: datetime,
    ) -> tuple[_Outcome | None, MissionAttempt | None]:
        """The attempt an execution-scoped result names in its envelope pair, updated to match it.

        The result's opinion of its attempt is the only evidence this message carries, so every
        fence the disposition form applies applies here too: the attempt must be this task's, must
        have run the dispatch the envelope names, and must be one this control targeted. A refusal
        never confirms that the attempt exists (§13.2, P04).
        """
        if message.attempt_id is None or message.dispatch_id is None:
            return None, None
        attempt = await self._attempt(space, message.attempt_id)
        if attempt is None:
            return (
                _refused(
                    message,
                    MissionErrorCode.EXECUTION_UNKNOWN,
                    f"no committed attempt {message.attempt_id}",
                ),
                None,
            )
        if attempt.task_id != task.task_id:
            return (
                _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    f"no committed attempt {message.attempt_id} for task {task.task_id}",
                ),
                None,
            )
        if message.dispatch_id != attempt.dispatch_id or message.owner_epoch != attempt.owner_epoch:
            return (
                _refused(
                    message,
                    MissionErrorCode.STALE_ATTEMPT,
                    f"attempt {attempt.attempt_id} ran under dispatch {attempt.dispatch_id} "
                    f"at epoch {attempt.owner_epoch}, not {message.dispatch_id} "
                    f"at {message.owner_epoch}",
                ),
                None,
            )
        if targets and attempt.attempt_id not in targets:
            return (
                _refused(
                    message,
                    MissionErrorCode.STALE_ATTEMPT,
                    f"control targets no attempt {attempt.attempt_id}",
                ),
                None,
            )
        stopped = payload.result is ControlResultValue.STOPPED
        return (
            None,
            attempt.model_copy(
                update={
                    "reconcile_result": payload.result.value,
                    "condition": ExecutionCondition.STOPPED if stopped else attempt.condition,
                    "stop_confirmed_at": (now if stopped else attempt.stop_confirmed_at),
                }
            ),
        )

    async def _on_input(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: InputProgressPayload,
    ) -> _Outcome:
        """Advance inputs only from evidence; an ACK alone leaves every phase where it is (I08)."""
        if message.owner_epoch != task.owner_epoch:
            return _refused(
                message, MissionErrorCode.STALE_OWNER, "input progress belongs to a fenced owner"
            )
        if task.lifecycle not in (
            TaskLifecycle.RUNNING,
            TaskLifecycle.WAITING,
            TaskLifecycle.PAUSING,
        ) or (task.lifecycle is TaskLifecycle.PAUSING and payload.phase is not InputPhase.RECEIVED):
            return _refused(
                message,
                MissionErrorCode.NOT_READY,
                "task no longer accepts execution input progress",
            )
        if task.binding is not None and (message.dispatch_id, message.attempt_id) != (
            task.binding.dispatch_id,
            task.binding.attempt_id,
        ):
            return _refused(
                message,
                MissionErrorCode.STALE_ATTEMPT,
                "input progress belongs to an earlier execution of this owner",
            )
        if not _unique(payload.delivery_keys):
            return _refused(
                message, MissionErrorCode.INVALID_MESSAGE, "a delivery key is reported twice"
            )
        processing = payload.phase is InputPhase.PROCESSING
        verified = payload.phase is InputPhase.PROCESSED
        failed = payload.phase is InputPhase.FAILED
        if payload.phase is not InputPhase.RECEIVED:
            attempt = await self._attempt(space, message.attempt_id or "")
            if attempt is None or attempt.task_id != task.task_id:
                return _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    "input progress has no committed execution attempt for this task",
                )
            if attempt.condition in _ENDED_EXECUTIONS or attempt.stop_requested_at is not None:
                return _refused(
                    message,
                    MissionErrorCode.NOT_READY,
                    "stopped or stopping execution cannot consume buffered input",
                )
        now = self._clock()
        # Both an input's assignments can be settled by one report (a retried input has more than
        # one binding, §322), and each settlement writes the SAME logical record. A plan may not
        # write one key twice ("its order would matter"), so the writes are collected under their
        # canonical key: the logical input is settled once, by the furthest claim.
        # Resolve every reported key before anything is written: a report is committed whole or not
        # at all, and whether a logical input's evidence has a home depends on what else the same
        # message names (§322). One report may settle both records of one input, in which case the
        # assignment is where the proof belongs. A settlement is collected apart from the report's
        # own writes and applied after them: the same message may name a logical input and the
        # assignment that already accepted it, and the accepted claim is the further verdict.
        resolved: list[tuple[str, MissionInput | MissionInputAttempt, PhaseStep]] = []
        covered: set[str] = set()
        for raw in payload.delivery_keys:
            record = await self._record(space, raw)
            if not isinstance(record, (MissionInput, MissionInputAttempt)):
                continue
            # An input key is sender-supplied and resolves to whatever record it names, so a key
            # committed for another task is refused rather than advanced under this sender's name.
            if record.task_id != task.task_id:
                return _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    f"no committed input {raw} for task {task.task_id}",
                )
            if isinstance(record, MissionInputAttempt) and (
                (record.owner_epoch, record.dispatch_id, record.attempt_id)
                != (message.owner_epoch, message.dispatch_id, message.attempt_id)
                or record.owner_epoch != task.owner_epoch
                or (
                    task.binding is not None
                    and (record.dispatch_id, record.attempt_id)
                    != (task.binding.dispatch_id, task.binding.attempt_id)
                )
                or (payload.assignment is not None and payload.assignment != record.binding)
            ):
                return _refused(
                    message,
                    MissionErrorCode.STALE_ATTEMPT,
                    "input progress names a different execution assignment",
                )
            if verified and isinstance(record, MissionInput):
                # §15 (doc §14 row for `input.progress`): a processed claim is accepted only with
                # an authorized assignment and per-input execution evidence, and §11 keeps that
                # evidence on `mission_input_attempts/…`, never on the logical input. Accepting it
                # here would move the status while dropping the proof on the floor.
                return _refused(
                    message,
                    MissionErrorCode.INVALID_MESSAGE,
                    f"input {raw} is the logical record; a processed claim names the assigned"
                    " input_attempts/ record that carries its evidence",
                )
            step = inputs.advance_phase(
                record.phase,
                processing_evidence=processing or verified,
                receipts_verified=verified,
                failed=failed,
            )
            if isinstance(record, MissionInputAttempt) and step.changed:
                # This assignment advances, so it keeps the report's evidence on its own record.
                covered.add(keys.input_record_key_of(record.task_id, record.input_key))
            resolved.append((raw, record, step))
        records: dict[str, MissionRecord] = {}
        settlements: dict[str, MissionRecord] = {}
        for raw, record, step in resolved:
            if not step.changed:
                # §321: an assignment that is already processed settles its logical input even
                # though the report moves nothing. The claim may have landed before the logical
                # record existed, or before this settlement existed, and a processed assignment is
                # terminal, so no later report would ever reach the settlement below. Without this
                # a finished input stays in the owed phases for the task's life (§247, §487).
                if isinstance(record, MissionInputAttempt):
                    settled = await self._settled_input(space, record, payload, now=now)
                    if settled is not None:
                        settlements[key_of(settled)] = settled
                continue
            if (
                isinstance(record, MissionInput)
                and payload.evidence_refs
                and key_of(record) not in covered
            ):
                # §322 keeps a claim's evidence on `mission_input_attempts/…`, and §321 gives the
                # logical record its queue and processing status only, so `_advanced` has no field
                # to keep `evidence_refs` in. `model_copy` does not validate, so accepting the
                # claim would move the phase while the proof vanished. Refusing keeps the status
                # reachable: the same claim sent without evidence still advances, and sent at the
                # assignment it keeps its evidence. A report that moves no phase has nothing to
                # lose, and one that names the assignment put the proof where it belongs.
                return _refused(
                    message,
                    MissionErrorCode.INVALID_MESSAGE,
                    f"input {raw} is the logical record, which keeps no evidence; name the"
                    " input_attempts/ record of its assignment, or send the status without it",
                )
            advanced = self._advanced(record, step.phase, payload, now=now)
            records[key_of(advanced)] = advanced
            if isinstance(advanced, MissionInputAttempt):
                settled = await self._settled_input(space, advanced, payload, now=now)
                if settled is not None:
                    settlements[key_of(settled)] = settled
        # §321: a settlement is the further verdict on a logical input, so it replaces whatever the
        # report itself wrote for that key. A sender may name the input and the assignment that
        # already accepted it in one message, and the report's own phase must not win by position.
        records.update(settlements)
        if not resolved:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                "none of the reported delivery keys is a committed input",
            )
        return _outcome(message, SubmitStatus.COMMITTED, records=tuple(records.values()), task=task)

    async def _settled_input(
        self,
        space: str,
        attempt: MissionInputAttempt,
        payload: InputProgressPayload,
        *,
        now: datetime,
    ) -> MissionRecord | None:
        """The logical input, settled by the assignment's accepted processing claim (§321).

        §11 keeps the claim and its evidence on ``mission_input_attempts/…`` and the logical
        record's queue and processing status on ``mission_inputs/…``. A processed claim may only
        name the assignment, so without this the logical input could never leave the pending set:
        ``TaskSnapshot.pending_count``/``backlog`` read its phase, and a finished input would be
        counted as backlog for the rest of the task's life (§247, §487).

        Only the accepted processing claim is copied. A claim that work has started stays on the
        assignment, which §322 makes the home of per-assignment progress, and a failed or
        re-opened assignment is not a verdict on the input — the work is still owed. An input that
        already left the owed phases has nothing left to settle either.
        """
        if attempt.phase is not InputPhase.PROCESSED:
            return None
        logical = await self._record(
            space, keys.input_record_key_of(attempt.task_id, attempt.input_key)
        )
        if not isinstance(logical, MissionInput):
            return None
        if logical.phase not in {InputPhase.RECEIVED, InputPhase.PROCESSING}:
            return None
        step = inputs.advance_phase(logical.phase, processing_evidence=True, receipts_verified=True)
        if not step.changed or step.phase is logical.phase:
            return None
        return self._advanced(logical, step.phase, payload, now=now)

    def _advanced(
        self,
        record: MissionInput | MissionInputAttempt,
        phase: InputPhase,
        payload: InputProgressPayload,
        *,
        now: datetime,
    ) -> MissionRecord:
        """The record with its phase advanced and only the fields its schema can keep.

        The claim's timestamps and evidence are written on the assignment's own record: §11 gives
        ``mission_input_attempts/…`` the received/processing/processed claim, its evidence and the
        accepted verdict, while ``mission_inputs/…`` carries the logical input's queue and
        processing status. Writing them on the logical record (the previous shape) put keys in a
        model that does not declare them, and ``model_copy`` does not validate, so the values never
        reached the serialised record — the evidence was silently discarded.
        """
        updates: dict[str, Any] = {"phase": phase}
        if isinstance(record, MissionInputAttempt):
            if phase is InputPhase.PROCESSING:
                updates["processing_at"] = now
            elif phase is InputPhase.PROCESSED:
                updates["processed_at"] = now
            if payload.evidence_refs:
                updates["evidence_refs"] = payload.evidence_refs
        else:
            updates["updated_at"] = now
        return record.model_copy(update=updates)

    async def _on_route(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: RouteRequestPayload,
    ) -> _Outcome:
        """Install or retire one route, decided by the deterministic subset proof (§10.1)."""
        granted = await self._record(space, keys.scope_key(payload.scope_id))
        if not isinstance(granted, MissionScope) or granted.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.SCOPE_DENIED,
                f"no scope {payload.scope_id} granted to task {task.task_id}",
            )
        now = self._clock()
        # Retiring is checked *before* the grant's own liveness and expiry: withdrawing a
        # subscription only ever removes work, so it must stay available after the authorization
        # that created the route has lapsed. Refusing it would leave a route nobody can retire.
        if payload.operation is RouteOperation.RETIRE:
            return await self._on_retire(space, task, message, payload, now=now)
        if not granted.live:
            return _refused(
                message,
                MissionErrorCode.SCOPE_DENIED,
                f"scope {granted.scope_id} was revoked",
            )
        if granted.expires_at is not None and granted.expires_at <= now:
            return _refused(
                message,
                MissionErrorCode.SCOPE_DENIED,
                f"scope {granted.scope_id} expired",
            )
        # An install is new authorization, so it is fenced by the owner epoch it is granted under:
        # a request that names an epoch the task or the grant has left would otherwise commit a
        # route the current owner never authorized, and recovery re-arms it after a restart (§17).
        if message.owner_epoch != task.owner_epoch or message.owner_epoch != granted.owner_epoch:
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                f"scope {granted.scope_id} is granted under epoch {granted.owner_epoch}",
            )
        verdict = self._verdict(granted, payload)
        if not verdict.in_scope:
            # An install outside the grant is refused, never downgraded: the three verdicts of
            # §10.1 are never merged, so nothing is installed to be widened later.
            return _refused(message, MissionErrorCode.SCOPE_DENIED, verdict.reason)
        route_id = payload.route_id or self._ids()
        # A route id is sender-chosen, so it can collide with one another task committed. Installing
        # over that record would end the other task's subscription and attribute its history to the
        # sender, so a foreign id is refused instead of silently taken over (§10.1).
        held = await self._record(space, keys.route_key(route_id))
        if isinstance(held, MissionRoute) and held.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                f"route {route_id} is committed to another task",
            )
        route = MissionRoute(
            route_id=route_id,
            task_id=task.task_id,
            scope_id=granted.scope_id,
            owner_epoch=message.owner_epoch,
            route_revision=0,
            matcher=payload.matcher,
            reason=payload.reason,
            state=RouteState.INSTALLED,
            # The real boundary is pinned inside the commit by the storage capability (§12.3);
            # a value read here could not be the one the route starts at.
            start_sequence=0,
            backfill_start_sequence=payload.backfill_start_sequence,
            backfill_end_sequence=payload.backfill_end_sequence,
            # A route never outlives the grant that authorized it: an install that omits
            # `requested_expiry` inherits the grant's bound rather than becoming perpetual, so
            # nothing keeps delivering after the authorization lapsed (§10.1).
            expires_at=_route_expiry(granted.expires_at, payload.requested_expiry),
            installed_at=now,
            created_at=now,
        )
        from ppma.common.mission_protocol import CoreToMission, RouteResultPayload

        notification = CoreToMission(
            message_id=self._ids(),
            space=space,
            task_id=task.task_id,
            owner_epoch=task.owner_epoch,
            task_revision=task.task_revision,
            occurred_at=now,
            type="route.result",
            payload=RouteResultPayload(
                request_message_id=message.message_id,
                scope_id=granted.scope_id,
                state=RouteState.INSTALLED,
                route_id=route_id,
                route_revision=route.route_revision,
                start_sequence=0,
            ),
        )
        intent = MissionOutbox(
            message_id=notification.message_id,
            task_id=task.task_id,
            kind=OutboxKind.ROUTE_RESULT,
            body=notification.model_dump(mode="json"),
            body_hash=body_digest(notification),
            owner_epoch=task.owner_epoch,
            created_at=now,
            updated_at=now,
        )
        return _outcome(
            message,
            SubmitStatus.COMMITTED,
            records=(route,),
            intents=(intent,),
            boundary_routes=(route_id,),
            task=task,
        )

    async def _on_retire(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: RouteRequestPayload,
        *,
        now: datetime,
    ) -> _Outcome:
        """Retire a committed route; retiring one is the current owner's own decision."""
        # Withdrawing a subscription only removes work, so the grant's liveness is not the fence
        # here — the owner epoch is. A request from a fenced epoch would end the subscription the
        # task's current owner still relies on, and a late one would rewrite why a route the
        # revoke or the task's end already retired went away (§10.1, ADR-0044 §6.1, #1152).
        if message.owner_epoch != task.owner_epoch:
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                f"task {task.task_id} is owned by epoch {task.owner_epoch}",
            )
        existing = await self._record(space, keys.route_key(payload.route_id or ""))
        if not isinstance(existing, MissionRoute) or existing.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                f"no route {payload.route_id} committed to task {task.task_id}",
            )
        if existing.state is RouteState.RETIRED:
            # Retirement is recorded once with the cause that ended it: a second retire would
            # replace "revoked" or "completed" with whatever a late sender claims.
            return _refused(
                message,
                MissionErrorCode.INVALID_MESSAGE,
                f"route {existing.route_id} is already retired",
            )
        retired = existing.model_copy(
            update={
                "state": RouteState.RETIRED,
                "retired_at": now,
                "retired_cause": payload.reason,
            }
        )
        return _outcome(message, SubmitStatus.COMMITTED, records=(retired,), task=task)

    def _verdict(self, granted: MissionScope, payload: RouteRequestPayload) -> scope.ScopeDecision:
        """The subset proof for one install: the matcher, then the limits (§10.1)."""
        matcher = payload.matcher
        if matcher is None:  # the payload's own validator already refuses this for install
            return scope.ScopeDecision(scope.ScopeVerdict.OUT_OF_SCOPE, "install needs a matcher")
        subset = scope.check_matcher_subset(granted.matcher, matcher)
        if not subset.in_scope:
            return subset
        return scope.check_route_limits(
            scope.GrantLimits(
                expiry=granted.expires_at,
                history_permitted=granted.historical,
                history_start_sequence=granted.history_start_sequence,
                history_end_sequence=granted.history_end_sequence,
                task_quota_per_hour=granted.task_quota_per_hour,
            ),
            payload,
        )

    async def _on_report(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: MissionReportPayload,
    ) -> _Outcome:
        """Record a report reference; a claim that work was processed is not evidence (I04/I08).

        Only an assignment record carries a verdict, and an unverified claim is recorded as
        exactly that: ``claim-unverified``, with the phase left where it was. A logical input has
        no verdict field and a claim is not evidence, so naming one here changes nothing about
        it: the phase moves only on evidence Core can verify (handoff 2026-10-22 §15).
        """
        records: list[MissionRecord] = []
        if payload.dispatch_result_ref is not None:
            from ppma.core.mission_control.operations import STAGED_PREFIX

            ref = payload.dispatch_result_ref
            staged = await self._state.get(space, ref) if ref.startswith(STAGED_PREFIX) else None
            if staged is None or (
                staged.value.get("task_id"),
                staged.value.get("dispatch_id"),
                staged.value.get("attempt_id"),
                staged.value.get("owner_epoch"),
            ) != (task.task_id, message.dispatch_id, message.attempt_id, message.owner_epoch):
                return _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    "report has no matching Core-staged result",
                )
            return _outcome(
                message,
                SubmitStatus.COMMITTED if staged.value.get("reviewed") else SubmitStatus.RECORDED,
                task=task,
            )
        recognized = 0
        if not _unique(payload.claimed_processed_input_keys):
            return _refused(
                message, MissionErrorCode.INVALID_MESSAGE, "a claimed input is reported twice"
            )
        for raw in payload.claimed_processed_input_keys:
            record = await self._record(space, raw)
            if not isinstance(record, (MissionInput, MissionInputAttempt)):
                continue
            # A claim names its inputs the same way progress does, so it is fenced the same way: a
            # key that resolves to another task's record never gains a verdict from this sender.
            if record.task_id != task.task_id:
                return _refused(
                    message,
                    MissionErrorCode.REFERENCE_UNAVAILABLE,
                    f"no committed input {raw} for task {task.task_id}",
                )
            recognized += 1
            if record.phase is InputPhase.PROCESSED:
                continue
            if not isinstance(record, MissionInputAttempt):
                continue
            records.append(record.model_copy(update={"accepted_verdict": "claim-unverified"}))
        if payload.claimed_processed_input_keys and not recognized:
            return _refused(
                message,
                MissionErrorCode.REFERENCE_UNAVAILABLE,
                "no claimed input resolves to a committed record",
            )
        return _outcome(message, SubmitStatus.COMMITTED, records=records, task=task)

    async def _on_decision_request(
        self,
        space: str,
        task: MissionTask,
        message: MissionToCore,
        payload: DecisionRequestPayload,
    ) -> _Outcome:
        """Record one decision request and gate it on what Core can actually verify (I05/I06)."""
        if (message.owner_epoch, message.task_revision) != (
            task.owner_epoch,
            task.task_revision,
        ) or (
            task.lifecycle in (TaskLifecycle.REVOKED, TaskLifecycle.COMPLETED, TaskLifecycle.FAILED)
        ):
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                "decision request no longer has the task's current authority",
            )
        now = self._clock()
        resolved = await self._dependencies(space, payload)
        found = await self._record(space, keys.decision_request_key(payload.request_id))
        existing = found if isinstance(found, MissionDecisionRequest) else None
        if (
            existing is not None
            and existing.owner_epoch is not None
            and (existing.owner_epoch, existing.task_revision)
            != (task.owner_epoch, task.task_revision)
        ):
            return _refused(
                message,
                MissionErrorCode.STALE_OWNER,
                "request ID belongs to an earlier task authority",
            )
        if existing is not None and (
            existing.question,
            existing.permission_request,
            existing.observation_event_ids,
            existing.requires_commits,
        ) != (
            payload.question,
            payload.permission_request,
            payload.observation_event_ids,
            payload.requires_commits,
        ):
            return _refused(
                message,
                MissionErrorCode.IDEMPOTENCY_CONFLICT,
                "request ID already identifies a different decision question",
            )
        if existing is not None and existing.task_id != task.task_id:
            return _refused(
                message,
                MissionErrorCode.SCOPE_DENIED,
                f"request {payload.request_id} belongs to another task",
            )
        readiness = dependencies.progress(resolved)
        outstanding = (*readiness.pending, *readiness.failed, *readiness.unavailable)
        # A request whose wake already fired is not pending: re-deriving READY would carry the
        # consumed wake_ref into a new status and leave it dormant, so keep the settled status.
        status = readiness.status()
        if existing is not None and existing.status in (
            DecisionStatus.WOKEN,
            DecisionStatus.RESOLVED,
        ):
            status = existing.status
        fresh = MissionDecisionRequest(
            request_id=payload.request_id,
            task_id=task.task_id,
            owner_epoch=task.owner_epoch,
            task_revision=task.task_revision,
            question=payload.question,
            reason=payload.reason,
            permission_request=payload.permission_request,
            observation_event_ids=payload.observation_event_ids,
            requires_commits=payload.requires_commits,
            dependencies=resolved,
            status=status,
            wake_ref=existing.wake_ref if existing is not None else None,
            resolution_ref=existing.resolution_ref if existing is not None else None,
            blocked_reason=(
                f"unmet dependencies: {', '.join(outstanding)}" if outstanding else None
            ),
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        # A request still waiting on something is recorded, not committed work: no decision was
        # made, so the obligation to ask must survive a restart (I06).
        extra: tuple[MissionWrite, ...] = ()
        if readiness.ready and (existing is None or existing.wake_ref is None):
            ref = wake_key(self._ids())
            fresh = fresh.model_copy(update={"wake_ref": ref})
            extra = (
                MissionWrite(
                    ref,
                    WakeNote(
                        kinds=("mission_decision",), refs=(payload.request_id,), at=now
                    ).model_dump(mode="json")
                    | {"text": payload.question, "mission_request_id": payload.request_id},
                ),
            )
        return _outcome(
            message,
            SubmitStatus.RECORDED if outstanding else SubmitStatus.COMMITTED,
            records=(fresh,),
            extra=extra,
            task=task,
        )

    async def _dependencies(
        self, space: str, payload: DecisionRequestPayload
    ) -> tuple[MissionDependency, ...]:
        """Every ``requires_commits`` entry with the state Core's own evidence supports."""
        now = self._clock()
        resolved: list[MissionDependency] = []
        for raw in payload.requires_commits:
            if not dependencies.is_commit_ref(raw):
                # A forged or foreign scheme is a routing error, not an unknown fact that might
                # still arrive, so it fails the dependency instead of holding it open (§16 I05).
                resolved.append(
                    MissionDependency(
                        ref=raw,
                        state=DependencyState.UNAVAILABLE,
                        detail="not a reference scheme Core owns",
                        resolved_at=now,
                    )
                )
                continue
            ref = dependencies.parse_commit_ref(raw)
            evidence = (
                await self._evidence.evidence(space, ref)
                if self._evidence is not None
                else dependencies.RefEvidence(found=False)
            )
            state = dependencies.dependency_state(evidence, kind=ref.kind)
            resolved.append(
                MissionDependency(
                    ref=raw,
                    state=state,
                    detail=state.value,
                    resolved_at=now if state is not DependencyState.PENDING else None,
                )
            )
        return tuple(resolved)

    # ---------------------------------------------------------------- reads

    async def _receipt(self, space: str, sender: str, message_id: str) -> MissionReceipt | None:
        """The receipt committed for ``message_id`` in ``sender``'s namespace, if any."""
        found = await self._record(space, keys.receipt_key(sender, message_id))
        return found if isinstance(found, MissionReceipt) else None

    async def _task(self, space: str, task_id: str) -> MissionTask | None:
        """The committed task record, or ``None`` when this space never recorded one."""
        found = await self._record(space, keys.task_key(task_id))
        return found if isinstance(found, MissionTask) else None

    async def _attempt(self, space: str, attempt_id: str) -> MissionAttempt | None:
        """The committed attempt record, or ``None`` when it was never recorded."""
        found = await self._record(space, keys.attempt_key(attempt_id))
        return found if isinstance(found, MissionAttempt) else None

    async def _control(self, space: str, identifier: str) -> MissionControl | None:
        """A committed control, matched by its control id or by the message id it was sent as."""
        direct = await self._record(space, keys.control_key(identifier))
        if isinstance(direct, MissionControl):
            return direct
        for record in await self._records(space):
            if isinstance(record, MissionControl) and identifier in {
                record.control_id,
                record.message_id,
            }:
                return record
        return None

    async def _record(self, space: str, key: str) -> MissionRecord | None:
        """One committed mission record; an unreadable record is absent, never trusted."""
        found = await self._state.get(space, key)
        if found is None:
            return None
        try:
            return parse_mission_record(found.key, found.value)
        except ValueError:
            return None

    async def _records(self, space: str) -> tuple[MissionRecord, ...]:
        """Every readable mission record in ``space``; used by the snapshot projection."""
        found: list[MissionRecord] = []
        for stored in await self._state.list(space, prefix=keys.MISSION_PREFIX):
            try:
                parsed = parse_mission_record(stored.key, stored.value)
            except ValueError:
                continue
            if parsed is not None:
                found.append(parsed)
        return tuple(found)

    def _snapshot(
        self, space: str, task: MissionTask, records: Sequence[MissionRecord]
    ) -> TaskSnapshot:
        """The authorized projection of one task, including the boundary each route started at."""
        scopes = tuple(
            ScopeSummary(
                scope_id=granted.scope_id,
                owner_epoch=granted.owner_epoch,
                task_revision=task.task_revision,
                expires_at=granted.expires_at,
                historical=granted.historical,
            )
            for granted in records
            if isinstance(granted, MissionScope) and granted.task_id == task.task_id
        )
        routes = [
            RouteSummary(
                route_id=route.route_id,
                scope_id=route.scope_id,
                route_revision=route.route_revision,
                start_sequence=route.start_sequence,
                owner_epoch=route.owner_epoch,
                state=route.state,
                installed=route.installed_at is not None,
            )
            for route in records
            if isinstance(route, MissionRoute) and route.task_id == task.task_id
        ]
        routes.sort(key=lambda route: (route.start_sequence, route.route_id))
        pending = [
            item
            for item in records
            if isinstance(item, MissionInput)
            and item.task_id == task.task_id
            and item.open
            and item.phase in {InputPhase.RECEIVED, InputPhase.PROCESSING}
        ]
        return TaskSnapshot(
            space=space,
            task_id=task.task_id,
            work_key=task.work_key,
            worker_key=task.worker_key,
            partition=task.partition,
            task_revision=task.task_revision,
            owner_epoch=task.owner_epoch,
            lifecycle=task.lifecycle,
            execution=task.execution,
            binding=task.binding,
            resource_locks=task.resource_locks,
            scopes=scopes,
            routes=tuple(routes),
            pending_count=len(pending),
            pending_oldest_at=min((item.registered_at for item in pending), default=None),
            backlog=len(pending) > inputs.PENDING_CAP,
            capabilities=task.capabilities,
            last_control_id=task.last_control_id,
            checkpoint_ref=task.checkpoint_ref,
            workspace_ref=task.workspace_ref,
            deadline_at=task.deadline_at,
            budget_usd=task.budget_usd,
            task_spec=task.next_spec,
            blocked_reason=task.blocked_reason,
            binding_owner_epoch=next(
                (
                    attempt.owner_epoch
                    for attempt in records
                    if isinstance(attempt, MissionAttempt)
                    and task.binding is not None
                    and attempt.attempt_id == task.binding.attempt_id
                ),
                None,
            ),
            stopped_attempts=tuple(
                RetainedAttempt(
                    owner_epoch=item.owner_epoch,
                    dispatch_id=item.dispatch_id,
                    attempt_id=item.attempt_id,
                )
                for item in records
                if isinstance(item, MissionAttempt)
                and item.task_id == task.task_id
                and item.condition is ExecutionCondition.STOPPED
                and item.stop_confirmed_at is not None
                and (
                    (task.binding is not None and item.attempt_id == task.binding.attempt_id)
                    or (
                        task.watch is not None
                        and task.checkpoint_ref == "staged_mission_results/" + item.attempt_id
                    )
                    or any(
                        isinstance(control, MissionControl)
                        and control.task_id == task.task_id
                        and control.state not in (ControlState.APPLIED, ControlState.STOPPED)
                        and item.attempt_id in _targets(control)
                        for control in records
                    )
                )
            ),
            retained_attempts=tuple(
                RetainedAttempt(
                    owner_epoch=attempt.owner_epoch,
                    dispatch_id=attempt.dispatch_id,
                    attempt_id=attempt.attempt_id,
                )
                for attempt in records
                if isinstance(attempt, MissionAttempt)
                and attempt.task_id == task.task_id
                and (
                    attempt.live
                    or (attempt.stop_requested_at is not None and attempt.stop_confirmed_at is None)
                )
            ),
        )

    # ---------------------------------------------------------------- plumbing

    async def _retired_routes(
        self, space: str, task: MissionTask, *, now: datetime, cause: str
    ) -> tuple[MissionRoute, ...]:
        """Every route still delivering for ``task``, retired because the task is gone."""
        return tuple(
            record.model_copy(
                update={"state": RouteState.RETIRED, "retired_at": now, "retired_cause": cause}
            )
            for record in await self._records(space)
            if isinstance(record, MissionRoute)
            and record.task_id == task.task_id
            and record.delivering
        )

    async def _held_locks(self, space: str, task: MissionTask) -> tuple[str, ...]:
        """The state keys of the business mutexes ``task`` still holds, deleted when it stops.

        What a stop releases is the held lock, not the task's record of which keys it wants: the
        plan stays on ``MissionTask.resource_locks`` so a resume re-acquires the same resources,
        while the Core-owned lock record (the authority for who holds what, §13.3) goes away.
        """
        return tuple(
            key_of(record)
            for record in await self._records(space)
            if isinstance(record, MissionResourceLock) and record.task_id == task.task_id
        )

    def _lock(self, space: str) -> asyncio.Lock:
        """The per-space lock that keeps two deliveries from racing one receipt."""
        lock = self._locks.get(space)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[space] = lock
        return lock


def _seam(committer: MissionCommitter) -> MissionCommitter:
    """The object that really publishes a mission plan: the Core's mission commit seam."""
    if not callable(getattr(committer, "commit_mission", None)):
        raise TypeError("mission messages need a committer with commit_mission (§12.2)")
    return committer
