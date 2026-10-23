"""Host-side inbound mission transport: authenticate, validate, dedupe, fan out (§14-§16).

Missions never reaches the Core's commit authority directly. Two Host jobs live here:

* :class:`MissionBridge` is the ``MissionGateway``/``TaskSnapshotReader`` Missions talks to. It
  binds a message to the authenticated sender namespace (``task:<task_id>``), validates a raw
  envelope through :func:`ppma.common.mission_protocol.parse_mission_to_core`, then hands the
  typed message to the Core as a ``MissionMessageTrigger`` on the Runtime's missions lane — the
  same ``EpistemicCore.handle`` as every other trigger, so a wake or continuation the Core owes is
  scheduled by the existing Runtime machinery instead of being lost. The receipt is read back from
  the Core's own durable record: the bridge never computes one, never commits, and never fabricates
  an acceptance.
* :func:`mission_lane_profile` tells the Runtime which lane such a trigger must run on, so a commit
  the Core must still make while the engine is offline (``ppma.core.triggers.is_model_free``) does
  not queue behind an item waiting on a model or on a dead Missions peer.

Nothing here reasons, writes storage or calls a model: the bridge is an authenticated adapter.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

from pydantic import ValidationError

from ppma.common.mission_protocol import (
    MISSION_TO_CORE_TYPES,
    MissionErrorCode,
    MissionProtocolError,
    MissionToCore,
    SnapshotRead,
    SnapshotReadStatus,
    SubmitReceipt,
    SubmitStatus,
    body_digest,
    error_of,
    parse_mission_to_core,
    rejected_submit,
)
from ppma.core.triggers import (
    BACKGROUND,
    MISSIONS,
    MissionMessageTrigger,
    Profile,
    Trigger,
    is_model_free,
)
from ppma.runtime.lanes import LaneItem, Lanes
from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

__all__ = [
    "LaneTriggerSink",
    "MissionBridge",
    "MissionCore",
    "MissionTriggerSink",
    "ReceiptWait",
    "build_mission_bridge",
    "mission_lane_profile",
    "sender_key_of",
]

ReceiptWait = Callable[[float], Awaitable[None]]
"""How the bridge waits between two receipt reads; a test injects a deterministic clock."""


def sender_key_of(task_id: str) -> str:
    """The authorization namespace of one task's messages: ``task:<task_id>`` (handoff §12.1).

    The Core re-verifies it against the committed ``MissionTask``, so the bridge derives it from
    the envelope rather than accepting a namespace a sender names for itself.
    """
    return f"task:{task_id}"


def mission_lane_profile(trigger: Trigger) -> Profile | None:
    """The lane profile a mission message must run on, or ``None`` when this is not one.

    A message the Core commits with no engine at all goes to ``MISSIONS``, which exists so such a
    commit never queues behind a model. One that needs an engine (``mission.report`` needs the
    Ingestor's review, ``decision.request`` the Commander) goes to ``BACKGROUND``: it may have to
    wait for that engine, and the missions lane must never be the place where it waits. The
    exemption itself is ``ppma.core.triggers.is_model_free(trigger)``; never re-derive either list.
    """
    if isinstance(trigger, MissionMessageTrigger):
        return MISSIONS if is_model_free(trigger) else BACKGROUND
    return None


def _consume(done: Any) -> None:
    """Consume a fire-and-forget task's outcome so asyncio never reports it as never retrieved."""
    if not done.cancelled():
        done.exception()


class MissionCore(Protocol):
    """The Core reads the Host bridge is allowed (handoff §9).

    There is deliberately no ``submit`` here: the Core is the sole commit authority and mission
    work reaches it only as a ``MissionMessageTrigger`` on the missions lane. The bridge reads the
    committed receipt back with :meth:`mission_receipt` and never manufactures one.
    """

    async def mission_receipt(
        self, space: str, message_id: str, *, sender_key: str, body_hash: str | None = None
    ) -> SubmitReceipt | None:
        """The durable receipt already committed for ``message_id``, or ``None``.

        ``body_hash`` is the digest of the message asking, so the same id used for other content
        comes back as an ``idempotency_conflict`` refusal rather than as a duplicate (§9.1).
        """
        ...

    async def get_mission_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """An authorized committed snapshot for one task; never direct Storage access."""
        ...


class MissionTriggerSink(Protocol):
    """Queues one typed mission trigger on the Runtime's missions lane (handoff §16)."""

    def queue(self, space: str, message: MissionToCore) -> Awaitable[None]:
        """Queue the trigger and settle when the Core has handled it; never a model call."""
        ...


async def _settled(future: Awaitable[Any]) -> None:
    """Await one lane future and discard its ``Handled``; a lane failure still propagates."""
    await future


class LaneTriggerSink:
    """The real sink: a ``MissionMessageTrigger`` on the lane its own work needs (§16)."""

    def __init__(self, lanes: Lanes) -> None:
        self._lanes = lanes

    def queue(self, space: str, message: MissionToCore) -> Awaitable[None]:
        """Submit the trigger; the returned awaitable settles when the lane's handler settles.

        The lane is the one ``mission_lane_profile`` names, so a message that must park until an
        engine is ready parks on the background lane and never on the missions lane: a parked item
        there would hold every stop confirmation and every receipt behind it (§16).
        """
        trigger = MissionMessageTrigger(space=space, message=message)
        profile = mission_lane_profile(trigger) or BACKGROUND
        future = self._lanes[profile.name].submit(LaneItem(trigger=trigger))
        return _settled(future)


class MissionBridge:
    """The Host's ``MissionGateway`` and ``TaskSnapshotReader`` (handoff §9, §14.2, §15)."""

    def __init__(
        self,
        core: MissionCore,
        sink: MissionTriggerSink,
        *,
        clock: Callable[[], datetime],
        wait: ReceiptWait | None = None,
        receipt_polls: int = 50,
        receipt_interval: float = 0.02,
        space: str | None = None,
    ) -> None:
        self._core = core
        self._sink = sink
        self._clock = clock
        self._wait = wait if wait is not None else asyncio.sleep
        self._receipt_polls = max(1, receipt_polls)
        self._receipt_interval = receipt_interval
        self._space = space
        """When set, the bridge is bound to one space and refuses a message from another."""
        self._pending: set[asyncio.Task[None]] = set()
        self._recorded = 0

    @property
    def recorded(self) -> int:
        """How many recorded mission envelopes the doorbell fan-out accepted (§14.2)."""
        return self._recorded

    async def submit(self, message: MissionToCore) -> SubmitReceipt:
        """``MissionGateway.submit``: record, commit or reject one typed message (§9).

        The receipt is the Core's own durable record. A message whose receipt is already there is
        returned as a duplicate without a second queue or a second commit, so a transport retry
        that reuses the same id and body is idempotent. A refusal is a structured terminal receipt.
        """
        if self._space is not None and message.space != self._space:
            return rejected_submit(
                message.message_id,
                error_of(
                    MissionErrorCode.SCOPE_DENIED,
                    f"space {message.space!r} is not this bridge's {self._space!r}",
                ),
            )
        return await self._accept(message)

    async def submit_raw(self, raw: Mapping[str, Any]) -> SubmitReceipt:
        """Validate one raw wire message, then ``submit`` it (handoff §6, §9).

        An unusable body comes back as a terminal rejection receipt for a usable message id. A raw
        map with no usable id raises: there is nothing to key an idempotency record on, and a
        fabricated success is forbidden.
        """
        try:
            message = parse_mission_to_core(raw)
        except MissionProtocolError as exc:
            identifier = raw.get("message_id")
            if not isinstance(identifier, str):
                raise
            try:
                return rejected_submit(identifier, exc.error)
            except ValidationError as invalid:
                raise MissionProtocolError(
                    MissionErrorCode.INVALID_MESSAGE,
                    f"unusable message id {identifier!r}",
                ) from invalid
        return await self.submit(message)

    async def get_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """``TaskSnapshotReader``: delegate one authorized committed read to the Core (§9)."""
        if not task_id:
            return SnapshotRead(
                status=SnapshotReadStatus.DENIED,
                error=error_of(MissionErrorCode.TASK_NOT_FOUND, "a snapshot read needs a task id"),
            )
        if self._space is not None and space != self._space:
            return SnapshotRead(
                status=SnapshotReadStatus.DENIED,
                error=error_of(
                    MissionErrorCode.SCOPE_DENIED,
                    f"space {space!r} is not this bridge's {self._space!r}",
                ),
            )
        return await self._core.get_mission_snapshot(space, task_id, min_revision=min_revision)

    def recorded_envelope(self, space: str, message: Message) -> dict[str, Any] | None:
        """The raw Missions -> Core envelope one recorded message carries, or ``None``.

        Missions may hand its message in through :meth:`submit`; when a mission envelope is instead
        recorded as an app message, its ``type`` is the mission type and its ``payload`` is the
        envelope body. The ledger already deduplicated on ``message.id``, so this is the only call
        for that id and the idempotency record is keyed by it.

        The four keys the Host owns are written last, so a body carrying its own ``message_id``,
        ``space`` or ``type`` cannot rename the message it is, nor file it under another space: an
        app message is data, and this is the boundary where it stops being able to speak for the
        transport (§14.1).
        """
        if message.type not in MISSION_TO_CORE_TYPES:
            return None
        if self._space is not None and space != self._space:
            # A bridge pinned to one space serves that space's envelopes and no other, so a
            # recorded message from elsewhere is left to the space that owns it.
            return None
        return {**message.payload, "type": message.type, "message_id": message.id, "space": space}

    def ingest_recorded(self, space: str, message: Message, seq: int) -> None:
        """The doorbell fan-out hook: accept one recorded envelope WITHOUT blocking (§14.2).

        The normal intake filter's hold must not suppress this consumer's obligation, so the
        doorbell calls it right after recording. It never waits on the missions lane, a model or a
        slow Missions peer: the envelope is scheduled as a background task, and the obligation is
        durable anyway (the ledger holds the fact and the Core keys the receipt by message id), so
        a crash before the task runs is recovered rather than lost. A non-mission message is left
        untouched.
        """
        raw = self.recorded_envelope(space, message)
        if raw is None:
            return
        task = asyncio.create_task(self._accept_raw(raw))
        self._pending.add(task)
        task.add_done_callback(self._forget)
        self._recorded += 1

    async def drain_pending(self) -> None:
        """Await the background envelopes the doorbell handed over; for an orderly shutdown."""
        pending = tuple(self._pending)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _forget(self, done: Any) -> None:
        """Drop a finished background envelope and consume its outcome (§14.2)."""
        self._pending.discard(done)
        _consume(done)

    async def _accept_raw(self, raw: Mapping[str, Any]) -> None:
        """Background: validate one doorbell-recorded envelope and hand it to the Core.

        A refusal is logged, never raised: the doorbell hook must not block intake, and the ledger
        already holds the recorded fact a retry or a repair reconciles from. Logging it keeps a
        malformed envelope from disappearing without a trace.
        """
        try:
            receipt = await self.submit_raw(raw)
        except MissionProtocolError as exc:
            logger.warning("a recorded mission envelope was rejected: %s", exc)
            return
        if receipt.status is SubmitStatus.REJECTED:
            explanation = receipt.error.explanation if receipt.error is not None else "no reason"
            logger.warning(
                "a recorded mission envelope %s was rejected: %s", receipt.message_id, explanation
            )

    async def _accept(self, message: MissionToCore) -> SubmitReceipt:
        """Dedupe against the durable receipt, queue the trigger, then read the receipt back."""
        sender = sender_key_of(message.task_id)
        digest = body_digest(message)
        recorded = await self._core.mission_receipt(
            message.space, message.message_id, sender_key=sender, body_hash=digest
        )
        if recorded is not None:
            # A stored refusal is returned as it was committed; a stored acceptance is the answer
            # to a retry of the same content, so only that one reads as a duplicate. Neither
            # queues anything: the id already has its answer (§9.1).
            if recorded.status is SubmitStatus.REJECTED:
                return recorded
            return recorded.model_copy(update={"duplicate": True})
        try:
            await self._sink.queue(message.space, message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a lane failure is transport, never an acceptance
            logger.warning(
                "mission message %s did not settle on the missions lane: %s",
                message.message_id,
                exc,
            )
            return rejected_submit(
                message.message_id,
                error_of(
                    MissionErrorCode.TEMPORARILY_UNAVAILABLE,
                    f"the missions lane did not settle: {exc}",
                ),
            )
        receipt = await self._read_back(
            message.space, message.message_id, sender=sender, body_hash=digest
        )
        if receipt is None:
            # The trigger settled without a committed receipt: durable pending, never approval.
            return SubmitReceipt(message_id=message.message_id, status=SubmitStatus.RECORDED)
        return receipt

    async def _read_back(
        self, space: str, message_id: str, *, sender: str, body_hash: str
    ) -> SubmitReceipt | None:
        """Wait, bounded, for the Core's durable receipt, then read it; never fabricate one."""
        for attempt in range(self._receipt_polls):
            if attempt:
                await self._wait(self._receipt_interval)
            receipt = await self._core.mission_receipt(
                space, message_id, sender_key=sender, body_hash=body_hash
            )
            if receipt is not None:
                return receipt
        return None


def build_mission_bridge(
    core: MissionCore,
    sink: MissionTriggerSink,
    *,
    clock: Callable[[], datetime],
    space: str | None = None,
    wait: ReceiptWait | None = None,
) -> MissionBridge:
    """Build the Host mission gateway/reader the Runtime holds (handoff §19, §20 slice 6).

    The composition root wires ``build_mission_bridge(core, LaneTriggerSink(lanes), clock=...)``
    and keeps the result as ``Runtime.missions``.
    """
    return MissionBridge(core, sink, clock=clock, space=space, wait=wait)
