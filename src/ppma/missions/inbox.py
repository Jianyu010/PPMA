"""The typed Host inbox over Missions' internal manager and asynchronous proxy.

Host injects the three authorized projections; the composition root owns their implementation.
The inbox only acknowledges local receipt. Control results travel separately through the
TaskManager's report callback, which can use ``protocol.control_result_message``.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from functools import partial

from ppma.common import mission_protocol as wire
from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.hyper_agent.ports.harness import DispatchEnvelope
from ppma.missions.protocol import project_control, project_input
from ppma.missions.proxy import MissionProxy
from ppma.missions.task_manager import InputDisposition, TaskSnapshot

SnapshotResolver = Callable[[wire.CoreToMission], Awaitable[TaskSnapshot]]
EnvelopeResolver = Callable[[wire.CoreToMission], Awaitable[DispatchEnvelope]]
ContentResolver = Callable[[wire.CoreToMission], Awaitable[str]]
RouteReceiver = Callable[[wire.CoreToMission], Awaitable[None]]

MAX_RECEIPTS = 256


class MissionProtocolInbox:
    """Implement MissionInbox using Host-authorized projections, never direct state access.

    Resolvers must verify committed authority and references before returning. In particular the
    snapshot resolver must preserve retained attempt epochs and the envelope resolver must return
    the actual authorized DispatchEnvelope, including its workspace, budget and tool clearance.
    Resolvers may raise MissionProtocolError for refusals or MissionTransportError to retry.
    """

    def __init__(
        self,
        proxy: MissionProxy,
        *,
        snapshot: SnapshotResolver,
        envelope: EnvelopeResolver,
        content: ContentResolver,
        route_result: RouteReceiver | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._proxy = proxy
        self._profiler = profiling.profiler
        self._snapshot = snapshot
        self._envelope = envelope
        self._content = content
        self._route_result = route_result
        self._inflight: dict[
            tuple[str, str, str], tuple[str, asyncio.Task[wire.DeliveryReceipt]]
        ] = {}
        self._receipts: OrderedDict[tuple[str, str, str], tuple[str, wire.DeliveryReceipt]] = (
            OrderedDict()
        )

    async def deliver(self, message: wire.CoreToMission) -> wire.DeliveryReceipt:
        """Accept typed delivery or refuse it explicitly; receipt never means processing."""
        with self._profiler.span("missions.inbox.deliver", component=Component.MISSIONS):
            return await self._accept(message)

    async def _accept(self, message: wire.CoreToMission) -> wire.DeliveryReceipt:
        key = (message.space, message.task_id, message.message_id)
        digest = wire.body_digest(message)
        prior = self._receipts.get(key)
        if prior is not None:
            if digest != prior[0]:
                return self._refuse(
                    message, wire.MissionErrorCode.IDEMPOTENCY_CONFLICT, "message ID reused"
                )
            self._receipts.move_to_end(key)
            # Re-delivered controls retry a previously failed result submission at the manager.
            if not isinstance(message.payload, wire.TaskControlPayload):
                return prior[1].model_copy(update={"duplicate": True})
        pending = self._inflight.get(key)
        if pending is not None:
            if digest != pending[0]:
                return self._refuse(
                    message, wire.MissionErrorCode.IDEMPOTENCY_CONFLICT, "message ID reused"
                )
            return await asyncio.shield(pending[1])
        if len(self._inflight) >= MAX_RECEIPTS:
            return self._refuse(
                message, wire.MissionErrorCode.TEMPORARILY_UNAVAILABLE, "inbox at capacity"
            )
        task = asyncio.create_task(self._checked(message, key, digest))
        self._inflight[key] = (digest, task)
        task.add_done_callback(partial(self._settled, key))
        return await asyncio.shield(task)

    def _settled(self, key: tuple[str, str, str], task: asyncio.Task[wire.DeliveryReceipt]) -> None:
        self._inflight.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _checked(
        self, message: wire.CoreToMission, key: tuple[str, str, str], digest: str
    ) -> wire.DeliveryReceipt:
        try:
            receipt = await self._deliver(message)
        except wire.MissionProtocolError as exc:
            return self._refuse(message, exc.error.code, exc.error.explanation)
        except ValueError:
            return self._refuse(
                message, wire.MissionErrorCode.INVALID_MESSAGE, "invalid authorized projection"
            )
        if receipt.status is wire.DeliveryStatus.RECEIVED:
            self._receipts[key] = (digest, receipt)
            self._receipts.move_to_end(key)
            while len(self._receipts) > MAX_RECEIPTS:
                self._receipts.popitem(last=False)
        return receipt

    async def _deliver(self, message: wire.CoreToMission) -> wire.DeliveryReceipt:
        payload = message.payload
        if isinstance(payload, wire.RouteResultPayload):
            if self._route_result is None:
                return self._refuse(
                    message,
                    wire.MissionErrorCode.CAPABILITY_UNSUPPORTED,
                    "no route-result receiver is configured",
                )
            await self._route_result(message)
            return self._received(message)
        snapshot = await self._snapshot(message)
        if (snapshot.space, snapshot.task_id) != (message.space, message.task_id):
            raise ValueError("snapshot names another task")
        if snapshot.task_revision < message.task_revision:
            return self._refuse(
                message, wire.MissionErrorCode.NOT_READY, "snapshot is behind delivery revision"
            )
        if not self._proxy.apply_snapshot(snapshot):
            return self._refuse(
                message, wire.MissionErrorCode.REVISION_CONFLICT, "snapshot cannot be applied"
            )
        if isinstance(payload, wire.TaskSnapshotPayload):
            return self._received(message)
        if isinstance(payload, wire.TaskControlPayload):
            envelope = (
                await self._envelope(message)
                if payload.operation in (wire.ControlOperation.START, wire.ControlOperation.RESUME)
                else None
            )
            receipt = await self._proxy.deliver_control(project_control(message, envelope=envelope))
            if receipt.status == "rejected":
                return self._refuse(
                    message,
                    wire.MissionErrorCode.IDEMPOTENCY_CONFLICT,
                    "control ID conflicts with in-flight control",
                )
            return self._received(message, duplicate=receipt.duplicate)
        projected = project_input(message, content_ref=await self._content(message))
        outcome = await self._proxy.deliver_input(message.space, projected)
        if outcome.disposition is not InputDisposition.RECEIVED:
            return self._refuse(
                message,
                wire.MissionErrorCode.NOT_READY
                if outcome.disposition is InputDisposition.DEFERRED
                else wire.MissionErrorCode.SCOPE_DENIED,
                "input was deferred"
                if outcome.disposition is InputDisposition.DEFERRED
                else "input was rejected",
            )
        return self._received(message, duplicate=outcome.duplicate)

    @staticmethod
    def _received(message: wire.CoreToMission, *, duplicate: bool = False) -> wire.DeliveryReceipt:
        payload = message.payload
        return wire.DeliveryReceipt(
            message_id=message.message_id,
            status=wire.DeliveryStatus.RECEIVED,
            delivery_key=payload.delivery_key
            if isinstance(payload, wire.EventInputPayload)
            else None,
            duplicate=duplicate,
        )

    @staticmethod
    def _refuse(
        message: wire.CoreToMission, code: wire.MissionErrorCode, explanation: str
    ) -> wire.DeliveryReceipt:
        return wire.DeliveryReceipt(
            message_id=message.message_id,
            status=wire.DeliveryStatus.REJECTED,
            error=wire.error_of(code, explanation),
        )
