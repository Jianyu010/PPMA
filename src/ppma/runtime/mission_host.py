"""Compose the real Missions peer and resolve committed authority at every handoff."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ppma.common import mission_protocol as wire
from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.core import records
from ppma.core.core import Core, Handled
from ppma.core.mission_control import keys
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.core.mission_control.locks import ENDED_EXECUTION_VALUES
from ppma.core.mission_control.models import (
    MissionAttempt,
    MissionControl,
    MissionInput,
    MissionOutbox,
)
from ppma.core.mission_control.operations import RESULT_ADAPTER, STAGED_PREFIX
from ppma.core.mission_control.review_retry import review_due
from ppma.core.triggers import TimerTrigger
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.replay import history
from ppma.hyper_agent.ports.ask import HistoryMessage
from ppma.hyper_agent.ports.harness import (
    ContextItem,
    DispatchEnvelope,
    DispatchResult,
    Harness,
    LiveInput,
)
from ppma.missions.checkout import CheckoutHarness, CheckoutPreparer
from ppma.missions.execution import StopRequest
from ppma.missions.executor import MissionExecutor
from ppma.missions.inbox import MissionProtocolInbox
from ppma.missions.protocol import control_result_message, project_snapshot
from ppma.missions.proxy import MissionProxy
from ppma.missions.sandbox import Sandbox
from ppma.missions.task_manager import (
    AttemptReference,
    ExecutionBinding,
    TaskControlResult,
    TaskInput,
    TaskManager,
    TaskSnapshot,
)
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)
Submit = Callable[[TimerTrigger], Awaitable[Handled]]

TERMINAL_WATCH_LIFECYCLES = ("revoked", "completed", "failed")
"""A task keeps its ``watch`` record after it ends; only a live one needs the drain (#170 F7)."""


def watches_need_poll(rows: Sequence[StateRecord]) -> bool:
    """Whether any watch is still live enough for ``watch_poll`` to act on."""
    return any(
        row.value.get("watch") and row.value.get("lifecycle") not in TERMINAL_WATCH_LIFECYCLES
        for row in rows
    )


def _refusal(exc: Exception) -> str:
    """What was wrong with a record, never what it contained (#1889 F5).

    ``ValidationError`` prints the value it refused as ``input_value``, and the refused value can
    be a mission input's content or its labels: cleared for the engine that runs the mission, not
    for this log. Only the failing field and the error type are reported.
    """
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}={error['type']}"
            for error in exc.errors()
        )
    return type(exc).__name__


@dataclass
class MissionPeer:
    """A space owns its own manager/report namespace, even if identifiers collide."""

    manager: TaskManager
    proxy: MissionProxy
    inbox: MissionProtocolInbox


class MissionHost:
    """A real MissionInbox, execution supervisor and gateway client; no state writes."""

    def __init__(
        self,
        core: Core,
        state: StateReader,
        gateway: wire.MissionGateway,
        harness: Harness,
        sandbox: Sandbox,
        submit: Submit,
        *,
        clock: Callable[[], datetime],
        mission_repos: Mapping[str, Path] | None = None,
        mission_code: bool = False,
        mission_prepare: CheckoutPreparer | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self.core, self.state, self.gateway = core, state, gateway
        self.sandbox, self.submit, self.clock = sandbox, submit, clock
        self._profiler = profiling.profiler
        self._profiling = profiling
        self.on_change: Callable[[], None] = lambda: None
        # The checkout is prepared inside the dispatch, so an export that cannot be made reaches
        # ``run_dispatch`` and becomes a FAILED proposal the Core reviews (#1661 F1).
        self._harness = CheckoutHarness(
            harness,
            mission_repos or {},
            clock=clock,
            code=mission_code,
            profiling=self._profiling,
            prepare=mission_prepare,
        )
        self.executor = MissionExecutor(
            self._harness,
            self._result,
            # A harness that declares live input gets the mailbox (ADR-0029 point 5); every
            # other engine keeps the input pending for its next turn (ADR-0044 §6.2).
            input_sink=(self._inject if self._harness.supports_live_input else None),
            clock=clock,
            on_finished=lambda: self.on_change(),
            profiling=self._profiling,
        )
        self.peers: dict[str, MissionPeer] = {}
        self.controls: dict[tuple[str, str, str], wire.CoreToMission] = {}
        self.bindings: dict[tuple[str, str], tuple[str, wire.CoreToMission, DispatchEnvelope]] = {}
        self.reports: dict[tuple[str, str, str, str], wire.MissionToCore] = {}
        self._closing = False
        self._surveyed: set[tuple[str, str]] = set()
        self._waiting: set[tuple[str, str]] = set()
        self._review_tasks: dict[tuple[str, str], asyncio.Task[bool]] = {}

    async def operation(self, space: str, kind: str, task_id: str, **values: Any) -> Handled:
        """All authoritative work enters Core.handle through the mechanical mission lane."""
        return await self.submit(
            TimerTrigger(
                space,
                new_ulid(),
                self.clock(),
                {"kind": "mission." + kind, "task_id": task_id, **values},
            )
        )

    async def start_dispatch(self, space: str, dispatch_id: str) -> None:
        """Commission the existing Core-approved dispatch, never a Host-created goal."""
        identity = (space, dispatch_id)
        try:
            await self.operation(space, "prepare", dispatch_id, dispatch_id=dispatch_id)
        except ValueError as exc:
            # A permanent refusal (an expired watch, a retired owner) must not abort the poll and
            # starve every other mission operation; the Core records its own refusal (#170 F10).
            # A dispatch the Core still holds queued may become preparable, so it stays tracked
            # instead of being orphaned; one it refused or dropped leaves the waiting set (#170
            # review F20).
            if await self._dispatch_queued(space, dispatch_id):
                self._waiting.add(identity)
                logger.warning("mission dispatch %s is not ready to prepare: %s", dispatch_id, exc)
            else:
                self._waiting.discard(identity)
                logger.warning("mission dispatch %s cannot be prepared: %s", dispatch_id, exc)
            return
        # A blocked prepare leaves the dispatch queued for the next poll; a committed refusal
        # fails it without creating the task, so that dispatch must never be prepared again.
        if await self.state.get(space, keys.task_key(dispatch_id)) is None and (
            await self._dispatch_queued(space, dispatch_id)
        ):
            self._waiting.add(identity)
        else:
            self._waiting.discard(identity)

    async def _dispatch_queued(self, space: str, dispatch_id: str) -> bool:
        record = await self.state.get(space, records.dispatch_key(dispatch_id))
        return record is not None and record.value.get("status") == DispatchStatus.QUEUED.value

    def peer(self, space: str) -> MissionPeer:
        """Inject authorized Host projections and the gateway-backed result callback."""
        if space not in self.peers:

            async def report(result: TaskControlResult) -> None:
                await self._control_result(space, result)

            manager = TaskManager(
                self.executor,
                report=report,
                input_injector=self.executor if self._harness.supports_live_input else None,
                profiling=self._profiling,
            )
            proxy = MissionProxy(manager, profiling=self._profiling)
            self.peers[space] = MissionPeer(
                manager,
                proxy,
                MissionProtocolInbox(
                    proxy,
                    snapshot=self._snapshot,
                    envelope=self._envelope,
                    content=self._content,
                    route_result=self._route_result,
                    profiling=self._profiling,
                ),
            )
        return self.peers[space]

    async def deliver(self, message: wire.CoreToMission) -> wire.DeliveryReceipt:
        """Accept only the exact immutable message committed in this space's outbox."""
        record = await self.state.get(message.space, keys.outbox_key(message.message_id))
        if record is None:
            raise wire.MissionProtocolError(
                wire.MissionErrorCode.AUTHORIZATION_REQUIRED, "no committed mission send intent"
            )
        intent = MissionOutbox.model_validate(record.value)
        if intent.body_hash != wire.body_digest(message) or intent.task_id != message.task_id:
            raise wire.MissionProtocolError(
                wire.MissionErrorCode.IDEMPOTENCY_CONFLICT,
                "message differs from its committed send intent",
            )
        if isinstance(message.payload, wire.TaskControlPayload):
            control_record = await self.state.get(
                message.space, keys.control_key(message.payload.control_id)
            )
            if control_record is None:
                raise ValueError("missing committed control")
            control = MissionControl.model_validate(control_record.value)
            if (control.task_id, control.message_id, control.commit_ref, control.target_epoch) != (
                message.task_id,
                message.message_id,
                message.payload.commit_ref,
                message.owner_epoch,
            ):
                raise ValueError("control does not match committed authorization")
            self.controls[(message.space, message.task_id, control.control_id)] = message
        return await self.peer(message.space).inbox.deliver(message)

    async def _snapshot(self, message: wire.CoreToMission) -> TaskSnapshot:
        read = await self.core.get_mission_snapshot(
            message.space, message.task_id, min_revision=message.task_revision
        )
        if read.status is not wire.SnapshotReadStatus.READY or read.snapshot is None:
            raise wire.MissionProtocolError(
                wire.MissionErrorCode.NOT_READY, "committed snapshot is unavailable"
            )
        snapshot = read.snapshot
        pending = None
        if isinstance(message.payload, wire.TaskControlPayload) and message.payload.operation in (
            wire.ControlOperation.START,
            wire.ControlOperation.RESUME,
        ):
            if (snapshot.owner_epoch, snapshot.task_revision) != (
                message.owner_epoch,
                message.task_revision,
            ):
                raise wire.MissionProtocolError(
                    wire.MissionErrorCode.STALE_OWNER, "launch intent has been superseded"
                )
            if snapshot.execution is wire.ExecutionCondition.STARTING:
                pending = message.payload.control_id
        return project_snapshot(
            snapshot,
            retained_attempts=tuple(
                AttemptReference(item.owner_epoch, item.dispatch_id, item.attempt_id)
                for item in snapshot.retained_attempts
            ),
            binding_owner_epoch=snapshot.binding_owner_epoch,
            pending_start_control_id=pending,
        )

    async def _envelope(self, message: wire.CoreToMission) -> DispatchEnvelope:
        if message.dispatch_id is None or message.attempt_id is None:
            raise ValueError("missing execution identity")
        key = (message.dispatch_id, message.attempt_id)
        prior = self.bindings.get(key)
        if prior is not None:
            if prior[0] != message.space or prior[1].task_id != message.task_id:
                raise ValueError("attempt is owned by another task")
            return prior[2]
        record = await self.state.get(message.space, records.dispatch_key(message.dispatch_id))
        request = records.dispatch_request(record.value) if record else None
        if request is None:
            raise ValueError("approved dispatch envelope unavailable")
        # Claim before creating any external execution. After restart, a claimed attempt with
        # no inspectable handle stays unknown; it must never be silently launched a second time.
        await self.operation(
            message.space,
            "claim",
            message.task_id,
            dispatch_id=message.dispatch_id,
            attempt_id=message.attempt_id,
            expected_revision=message.task_revision,
            expected_epoch=message.owner_epoch,
        )
        task_record = await self.state.get(message.space, keys.task_key(message.task_id))
        workspace_id = (
            str(task_record.value.get("source_dispatch_id") or message.dispatch_id)
            if task_record
            else message.dispatch_id
        )
        if self.sandbox.path(workspace_id).is_symlink():
            raise ValueError("task workspace cannot be a symbolic link")
        workspace = await asyncio.to_thread(self.sandbox.reopen, workspace_id)
        context = request.context
        claimed = await self.state.get(message.space, records.dispatch_key(message.dispatch_id))
        for assignment_key in claimed.value.get("mission_context", []) if claimed else []:
            assignment = await self.state.get(message.space, str(assignment_key))
            item = (
                await self.state.get(
                    message.space,
                    keys.input_record_key_of(message.task_id, str(assignment.value["input_key"])),
                )
                if assignment
                else None
            )
            if item is not None and item.value.get("content"):
                content = wire.ContentRef.model_validate(item.value["content"])
                context += (
                    ContextItem(
                        ref=str(assignment_key),
                        content=content.text or content.ref or "",
                        sensitivity=frozenset(label.value for label in content.labels),
                    ),
                )
        transcript: tuple[HistoryMessage, ...] = ()
        if request.work is not None:
            worker_record = await self.state.get(message.space, worker_record_key(request.work))
            if worker_record is not None:
                worker = parse_worker(worker_record.value)
                if worker.running == message.dispatch_id:
                    transcript = tuple(history(item) for item in worker.transcript)
        envelope = DispatchEnvelope(
            dispatch_id=message.dispatch_id,
            space=message.space,
            goal=request.goal,
            completion_criteria=request.completion_criteria,
            context=context,
            tool_scope=request.tool_scope,
            budget=request.budget,
            deadline=request.deadline,
            stop_conditions=request.stop_conditions,
            workspace=workspace,
            sensitivity=request.sensitivity,
            difficulty=request.difficulty,
            transcript=transcript,
            preferred_engine=request.preferred_engine,
            preferred_trust_generation=request.preferred_trust_generation,
            work=request.work,
            instructions=MISSION_FRAMING,
            answer_schema=MISSION_ANSWER_SCHEMA,
        )
        self.bindings[key] = (message.space, message, envelope)
        return envelope

    async def _content(self, message: wire.CoreToMission) -> str:
        payload = message.payload
        if not isinstance(payload, wire.EventInputPayload):
            raise ValueError("expected event.input")
        record = await self.state.get(message.space, payload.delivery_key)
        if record is None or record.value.get("task_id") != message.task_id:
            raise ValueError("input assignment is unavailable")
        return payload.delivery_key

    async def _inject(self, binding: ExecutionBinding, message: TaskInput) -> bool:
        """Resolve one committed input and hand it to a running attempt's harness (#279).

        The harness never reads PPMA state: the Host resolves the ``content_ref`` assignment to
        the input's committed content, exactly as it resolves the context envelope. A content
        that is no longer committed is refused rather than invented, so the Core keeps the input
        pending for the next authorized turn (ADR-0044 §6.2).

        The input must be the one *this attempt* is running for. The task comes from the start the
        Host registered for the attempt, not from the message: an input whose own assignment and
        record agree with a different task would otherwise be resolved and handed over, and the
        labels travel with the content. The resolved record must also be the input Missions
        deduplicated on — its ``(task, event, kind)`` is the delivery key, so a record for another
        input is refused rather than labelled with a key that never covered it.
        """
        space = binding.envelope.space
        started = self.bindings.get((binding.dispatch_id, binding.attempt_id))
        if started is None or started[1].task_id != message.task_id:
            return False
        try:
            live = await self._resolved_input(space, message)
        except (ValidationError, ValueError) as exc:
            logger.warning(
                "mission input %s could not be resolved: %s", message.delivery_key, _refusal(exc)
            )
            return False
        if live is None:
            return False
        try:
            return await self._harness.deliver(binding.dispatch_id, live)
        except Exception as exc:  # an adapter that throws must still leave the input pending
            logger.warning(
                "mission input %s was not taken: %s", message.delivery_key, type(exc).__name__
            )
            return False

    async def _resolved_input(self, space: str, message: TaskInput) -> LiveInput | None:
        """The input this message names, or ``None`` when the committed records do not agree."""
        assignment = await self.state.get(space, message.content_ref)
        if assignment is None or assignment.value.get("task_id") != message.task_id:
            return None
        input_key = assignment.value.get("input_key")
        if not input_key:
            return None
        item = await self.state.get(
            space, keys.input_record_key_of(message.task_id, str(input_key))
        )
        if item is None or not item.value.get("content"):
            return None
        record = MissionInput.model_validate(item.value)
        if (record.task_id, record.event_id, record.input_kind) != message.delivery_key:
            return None
        content = wire.ContentRef.model_validate(item.value["content"])
        text = content.text or content.ref
        if not text:
            return None
        return LiveInput(
            message.delivery_key,
            text,
            frozenset(label.value for label in content.labels),
        )

    async def _route_result(self, message: wire.CoreToMission) -> None:
        await self._snapshot(message)

    async def _submit(self, message: wire.MissionToCore) -> None:
        receipt = await self.gateway.submit(message)
        if receipt.message_id != message.message_id:
            raise ValueError("Core returned a receipt for another proposal")
        if receipt.status is wire.SubmitStatus.REJECTED:
            if receipt.error is not None and receipt.error.retryable:
                raise wire.MissionTransportError("Core temporarily refused the result proposal")
            raise ValueError("Core rejected the result proposal")

    async def _control_result(self, space: str, result: TaskControlResult) -> None:
        request = self.controls[(space, result.task_id, result.control_id)]
        signature = repr(result)
        key = (space, result.task_id, result.control_id, signature)
        report = self.reports.get(key)
        if report is not None and result.kind.value == "unknown":
            receipt = await self.core.mission_receipt(
                space,
                report.message_id,
                sender_key="task:" + result.task_id,
                body_hash=wire.body_digest(report),
            )
            if receipt is not None and receipt.status is wire.SubmitStatus.COMMITTED:
                # This is another real reconciliation after a recorded unknown, not a
                # transport retry of an unacknowledged proposal. Give the new observation an ID.
                report = None
        if report is None:
            report = control_result_message(
                request, result, message_id=new_ulid(), occurred_at=self.clock()
            )
            self.reports[key] = report
        await self._submit(report)
        if (
            result.kind.value == "applied"
            and request.dispatch_id
            and request.attempt_id
            and (
                isinstance(request.payload, wire.TaskControlPayload)
                and request.payload.operation
                in (wire.ControlOperation.START, wire.ControlOperation.RESUME)
            )
        ):
            read = await self.core.get_mission_snapshot(space, request.task_id)
            if read.snapshot is None or read.snapshot.lifecycle not in (
                wire.TaskLifecycle.RUNNING,
                wire.TaskLifecycle.WAITING,
            ):
                return
            status = wire.MissionToCore(
                message_id=new_ulid(),
                space=space,
                task_id=request.task_id,
                owner_epoch=request.owner_epoch,
                task_revision=request.task_revision,
                dispatch_id=request.dispatch_id,
                attempt_id=request.attempt_id,
                occurred_at=self.clock(),
                type="execution.status",
                payload=wire.ExecutionStatusPayload(
                    status=wire.ExecutionCondition.RUNNING, status_sequence=1
                ),
            )
            receipt = await self.gateway.submit(status)
            if receipt.status is wire.SubmitStatus.REJECTED and (
                receipt.error is None
                or receipt.error.code is not wire.MissionErrorCode.STALE_ATTEMPT
            ):
                raise wire.MissionTransportError("execution telemetry was not accepted")
            record = await self.state.get(space, records.dispatch_key(request.dispatch_id))
            assigned = tuple(record.value.get("mission_context", ())) if record else ()
            if assigned:
                progress_key = (space, result.task_id, result.control_id, "input.progress")
                progress = self.reports.get(progress_key)
                if progress is None:
                    progress = wire.MissionToCore(
                        message_id=new_ulid(),
                        space=space,
                        task_id=request.task_id,
                        owner_epoch=request.owner_epoch,
                        task_revision=request.task_revision,
                        dispatch_id=request.dispatch_id,
                        attempt_id=request.attempt_id,
                        occurred_at=self.clock(),
                        type="input.progress",
                        payload=wire.InputProgressPayload(
                            delivery_keys=assigned,
                            phase=wire.InputPhase.PROCESSING,
                            assignment=keys.binding_key(
                                request.owner_epoch, request.dispatch_id, request.attempt_id
                            ),
                        ),
                    )
                    self.reports[progress_key] = progress
                await self._submit(progress)

    async def _result(self, binding: ExecutionBinding, result: DispatchResult) -> None:
        """The host's own wiring step: one finished run delivered back into Core (#1530 §7)."""
        with self._profiler.span("mission_host.delivery", component=Component.HOST):
            await self._deliver(binding, result)

    async def _deliver(self, binding: ExecutionBinding, result: DispatchResult) -> None:
        """The delivery itself, inside its ``mission_host.delivery`` span."""
        space, request, envelope = self.bindings[(binding.dispatch_id, binding.attempt_id)]
        artifacts = []
        for artifact in result.artifacts:
            path = (envelope.workspace / artifact.path).resolve(strict=True)
            if (
                not path.is_relative_to(envelope.workspace.resolve())
                or path.stat().st_size > 16 * 1024 * 1024
            ):
                raise ValueError("artifact escapes its workspace or exceeds storage bound")
            stored = await self.core.store_file(
                space,
                await asyncio.to_thread(path.read_bytes),
                mime_type=artifact.mime_type or "application/octet-stream",
                origin_uri=str(artifact.path),
            )
            artifacts.append(
                {**asdict(stored), "name": str(artifact.path), "description": artifact.description}
            )
        rendered = RESULT_ADAPTER.dump_python(result, mode="json")
        await self.operation(
            space,
            "stage",
            request.task_id,
            dispatch_id=binding.dispatch_id,
            attempt_id=binding.attempt_id,
            result=rendered,
            artifacts=tuple(
                {**item, "created_at": item["created_at"].isoformat()} for item in artifacts
            ),
        )
        self._queue_review(space, binding.attempt_id)

    def _queue_review(self, space: str, attempt_id: str) -> None:
        """Review durable proposals independently of physical controls and the mechanical drain.

        A parked engine may hold a background report, never the executor result lock or Host
        control delivery. At most one report per attempt and 64 per Host are in flight; the
        durable staged records are retried after failure/restart or when a batch slot opens.
        """
        key = (space, attempt_id)
        if self._closing or key in self._review_tasks or len(self._review_tasks) >= 64:
            return

        async def review() -> bool:
            staged = await self.state.get(space, STAGED_PREFIX + attempt_id)
            if staged is None or not review_due(staged.value, self.clock()):
                return False
            try:
                await self._send_staged(space, attempt_id)
            except wire.MissionTransportError:
                # No model review was attempted: normal bounded Host polling retries this.
                return False
            current = await self.state.get(space, STAGED_PREFIX + attempt_id)
            return current is not None and bool(current.value.get("reviewed"))

        task = asyncio.create_task(review())
        self._review_tasks[key] = task

        def finished(done: asyncio.Task[bool]) -> None:
            self._review_tasks.pop(key, None)
            if done.cancelled():
                return
            if (error := done.exception()) is not None:
                logger.warning("staged mission review remains owed: %s", error)
            elif done.result():
                self.on_change()
            # Failed or merely recorded review remains durable and uses normal poll/retry
            # scheduling. Immediately waking its own producer would form an unbounded hot loop.

        task.add_done_callback(finished)

    async def _send_staged(self, space: str, attempt_id: str) -> None:
        staged = await self.state.get(space, STAGED_PREFIX + attempt_id)
        if staged is None or staged.value.get("reviewed"):
            return
        read = await self.core.get_mission_snapshot(space, str(staged.value["task_id"]))
        if read.status is wire.SnapshotReadStatus.NOT_READY:
            raise wire.MissionTransportError("staged result snapshot is not ready")
        if read.snapshot is None:
            raise ValueError("staged result lost its task")
        key = (space, str(staged.value["task_id"]), attempt_id, "mission.report")
        message = self.reports.get(key)
        if message is None:
            message = wire.MissionToCore(
                message_id=new_ulid(),
                space=space,
                task_id=str(staged.value["task_id"]),
                owner_epoch=int(staged.value["owner_epoch"]),
                task_revision=read.snapshot.task_revision,
                dispatch_id=str(staged.value["dispatch_id"]),
                attempt_id=attempt_id,
                occurred_at=self.clock(),
                type="mission.report",
                payload=wire.MissionReportPayload(
                    report_ref=staged.key, dispatch_result_ref=staged.key
                ),
            )
            self.reports[key] = message
        await self._submit(message)

    async def recover(self, space: str) -> None:
        """Replay staged results; never infer stop from an absent process handle."""
        for record in await self.state.list(space, prefix=keys.ATTEMPTS_PREFIX):
            attempt = MissionAttempt.model_validate(record.value)
            identity = (space, attempt.attempt_id)
            if (
                not attempt.live
                or not attempt.launch_claimed
                or identity in self._surveyed
                or (attempt.dispatch_id, attempt.attempt_id) in self.bindings
            ):
                continue
            read = await self.core.get_mission_snapshot(space, attempt.task_id)
            if read.snapshot is None:
                continue
            observed = await self.executor.inspect(
                StopRequest("restart-inspection", attempt.dispatch_id, attempt.attempt_id)
            )
            status = wire.ExecutionCondition(observed.value)
            receipt = await self.gateway.submit(
                wire.MissionToCore(
                    message_id=new_ulid(),
                    space=space,
                    task_id=attempt.task_id,
                    owner_epoch=attempt.owner_epoch,
                    task_revision=read.snapshot.task_revision,
                    dispatch_id=attempt.dispatch_id,
                    attempt_id=attempt.attempt_id,
                    occurred_at=self.clock(),
                    type="execution.status",
                    payload=wire.ExecutionStatusPayload(
                        status=status, status_sequence=attempt.status_sequence + 1
                    ),
                )
            )
            if receipt.status is not wire.SubmitStatus.REJECTED:
                self._surveyed.add(identity)
        for record in await self.state.list(space, prefix=STAGED_PREFIX):
            if not record.value.get("reviewed"):
                self._queue_review(space, record.key.removeprefix(STAGED_PREFIX))
            elif not self.executor.owns_attempt(
                str(record.value["dispatch_id"]), str(record.value["attempt_id"])
            ):
                task_record = await self.state.get(
                    space, keys.task_key(str(record.value["task_id"]))
                )
                if (
                    task_record is None
                    or task_record.value.get("lifecycle") not in ("completed", "failed", "revoked")
                    or task_record.value.get("execution") not in ENDED_EXECUTION_VALUES
                ):
                    continue
                workspace_id = str(
                    task_record.value.get("source_dispatch_id") or record.value["dispatch_id"]
                )
                path = self.sandbox.path(workspace_id)
                if path.exists():
                    await asyncio.to_thread(self.sandbox.remove, workspace_id)

    async def poll(self, space: str) -> None:
        """Perform bounded Core work before draining sends; results remain durable on failure."""
        tasks = await self.state.list(space, prefix=keys.TASKS_PREFIX)
        if not self._waiting and not tasks:
            return
        for pending_space, dispatch_id in sorted(self._waiting)[:64]:
            if pending_space == space:
                await self.start_dispatch(space, dispatch_id)
        if watches_need_poll(tasks):
            await self.operation(space, "watch_poll", "all")
        await self.operation(space, "scan", "all")
        await self.operation(space, "decisions", "all")
        await self.operation(space, "transport", "all")
        await self.executor.retry_pending_results()
        await self.recover(space)

    def busy(self) -> bool:
        """Live Missions work participates in Runtime.settle."""
        return self.executor.busy() or bool(self._review_tasks)

    async def close(self) -> None:
        """Stop execution while Core lanes are still open to accept final proposals."""
        self._closing = True
        reviews = tuple(self._review_tasks.values())
        for task in reviews:
            task.cancel()
        await asyncio.gather(*reviews, return_exceptions=True)
        await self.executor.close()
        for peer in self.peers.values():
            await peer.proxy.drain()
