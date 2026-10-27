"""Doorbell & ingress: validate a batch, then record and route it (ARCHITECTURE.md §2, 01).

Every inbound message enters here. The whole batch is validated first so a rejected batch records
nothing (docs/contract.md §8): a message whose ``source.app`` is not the caller's app (403
``forbidden``, ADR-0030), a ``kind: command`` message, a space disagreement, or any message
failing the contract's ingress rules raises ``IngestRejected`` with the matching error code.
Accepted messages are recorded through the Core (dedupe on id); non-duplicates are then routed,
screened by the intake filters, and submitted to a lane fire-and-forget, so the doorbell never
awaits a model. An event an intake filter holds back (ADR-0042) is not queued: its hold is one
small model-free commit the doorbell does await, so the hold is on record before the batch is
acknowledged, and recovery never has to tell a held event from an unhandled one.

Dedupe is kept even when a message's handling later fails: a resend is still dropped. What makes a
lost event visible is not a resend path but the failure recorded through the Core (PPMA#109) — a
`ppma.trigger_failed` ledger event and an explainable NOOP decision.
"""

from collections.abc import Callable, Sequence
from typing import Protocol

from ppma.core.core import Core
from ppma.core.triggers import EventTrigger
from ppma.runtime.filter import IntakeFilters
from ppma.runtime.ingress.router import Routing
from ppma.runtime.lanes import LaneItem, Lanes
from ppma_contracts.envelope import Message
from ppma_contracts.errors import COMMANDS_NOT_ACCEPTED, FORBIDDEN, SPACE_MISMATCH, VALIDATION
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.standard import COMMAND_OUTCOME, check_inbound


class MissionFanout(Protocol):
    """Told after the doorbell records a message, so no mission obligation is lost (§14.2).

    Recording is a fact with two independent consumer obligations: the normal Core consumer
    (router, intake filters, lane) and the mission consumer (matching committed routes, then
    registering durable input). A normal filter's hold must therefore never short-circuit the
    mission side, and the mission side must never block the doorbell: an implementation may only
    wake a durable scan or schedule model-free work, never await a model or a slow Missions peer.
    """

    def ingest_recorded(self, space: str, message: Message, seq: int) -> None:
        """Note one recorded message; returns immediately and never awaits."""
        ...


class IngestRejected(Exception):
    """A batch was rejected as a whole; ``code``/``detail``/``ids`` map to ``ErrorResponse``."""

    def __init__(self, code: str, detail: str, ids: list[str], *, status: int = 422) -> None:
        self.status = status
        self.code = code
        self.detail = detail
        self.ids = ids
        super().__init__(f"{code}: {detail}")


class Doorbell:
    """Validates, records and routes inbound messages (docs/contract.md §8)."""

    def __init__(
        self,
        core: Core,
        router: Routing,
        lanes: Lanes,
        *,
        filters: IntakeFilters | None = None,
        missions: Sequence[MissionFanout] = (),
    ) -> None:
        self._core = core
        self._router = router
        self._lanes = lanes
        self.filters = filters
        """Holds back app events an intake filter matches, before the gate (ADR-0042)."""
        self.missions = tuple(missions)
        """Mission consumers told after every recorded message (handoff 2026-10-22 §14.2)."""
        self.on_outcome: Callable[[str | None], None] | None = None
        """Told the causation id of every accepted ``command.outcome`` (the owed answers)."""

    async def ingest(
        self, space: str, batch: MessageBatch, *, source_app: str | None = None
    ) -> IngestResult:
        """Validate ``batch`` as a whole, then record it.

        ``source_app`` is the app the caller authenticated as (ADR-0030 decision 4): every
        message must carry it as ``source.app``. ``None`` means an unbound caller (dev auth,
        in-process callers), whose messages may name any app.
        """
        if source_app is not None:
            foreign = [m.id for m in batch.messages if m.source.app != source_app]
            if foreign:
                raise IngestRejected(
                    FORBIDDEN,
                    f"the token is bound to app {source_app!r}; every message's source.app "
                    "must be that app",
                    foreign,
                    status=403,
                )
        command_ids = [message.id for message in batch.messages if message.is_command]
        if command_ids:
            raise IngestRejected(
                COMMANDS_NOT_ACCEPTED,
                "apps send events only; a batch containing a command is rejected",
                command_ids,
            )
        mismatched = [message.id for message in batch.messages if message.space != space]
        if mismatched:
            raise IngestRejected(
                SPACE_MISMATCH,
                "message space disagrees with the request path",
                mismatched,
            )

        problems: list[str] = []
        offending_ids: list[str] = []
        for message in batch.messages:
            reasons = check_inbound(message)
            if reasons:
                offending_ids.append(message.id)
                problems.extend(reasons)
        if problems:
            raise IngestRejected(VALIDATION, "; ".join(problems), offending_ids)

        accepted: list[str] = []
        duplicates: list[str] = []
        for message in batch.messages:
            fresh = await self.record(space, message)
            if fresh and self.on_outcome is not None and message.type == COMMAND_OUTCOME:
                self.on_outcome(message.causation_id)
            (accepted if fresh else duplicates).append(message.id)
        return IngestResult(accepted=accepted, duplicates=duplicates)

    async def record(self, space: str, message: Message) -> bool:
        """Record one accepted message and route it to a lane; ``False`` if it is a duplicate.

        The mission fan-out runs right after the ledger accepts the message and before the intake
        filters screen it, so a normal hold can never suppress the mission consumer's obligation
        (handoff §14.2). The ledger's idempotent append means it runs exactly once per message id.
        """
        result = await self._core.ingest(message)
        if result.duplicate:
            return False
        for consumer in self.missions:
            consumer.ingest_recorded(space, message, result.entry.seq)
        lane_name = await self._router.route(message)
        if self.filters is not None and await self.filters.screen(
            space, result.entry.seq, message, lane_name
        ):
            return True
        if lane_name is not None:
            self._lanes[lane_name].submit_detached(
                LaneItem(trigger=EventTrigger(space=space, seq=result.entry.seq, message=message))
            )
        return True
