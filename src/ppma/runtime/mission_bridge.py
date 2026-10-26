"""Host-only inbound mission transport: validate and dedupe trusted peer messages (§14-§16).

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

Only the in-process Missions peer receives this gateway. App events never enter this adapter: an
app-reported type/task id is data, not proof that the sender owns that Mission. Ordinary app
events may still wake the separate durable route scanner without becoming protocol traffic.
Nothing here reasons, writes storage or calls a model.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

from pydantic import ValidationError

from ppma.common.mission_protocol import (
    MissionErrorCode,
    MissionProtocolError,
    MissionReportPayload,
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

    The Core re-verifies it against the committed ``MissionTask``. This namespace correlates
    trusted in-process peer messages; deriving it from a task id does not authenticate an app.
    The bridge must never be exposed as an app event consumer.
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
    """The Host-only ``MissionGateway``/``TaskSnapshotReader`` for its in-process peer.

    ``submit`` and ``submit_raw`` are internal capabilities, not app event ingress.
    """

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

    async def _accept(self, message: MissionToCore) -> SubmitReceipt:
        """Dedupe against the durable receipt, queue the trigger, then read the receipt back."""
        sender = sender_key_of(message.task_id)
        digest = body_digest(message)
        recorded = await self._core.mission_receipt(
            message.space, message.message_id, sender_key=sender, body_hash=digest
        )
        # A report's receipt is committed RECORDED before its review runs; only the review
        # upgrades it to COMMITTED. Answering that id as a plain duplicate would strand the
        # staged result, so a REPORTED-but-unreviewed report is queued again: the Core keeps the
        # one receipt and re-runs the review. Every other stored receipt is final.
        review_owed = (
            recorded is not None
            and recorded.status is SubmitStatus.RECORDED
            and isinstance(message.payload, MissionReportPayload)
        )
        if recorded is not None and not review_owed:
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
