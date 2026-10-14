"""Doorbell & ingress: validate a batch, then record and route it (ARCHITECTURE.md §2, 01).

Every inbound message enters here. The whole batch is validated first so a rejected batch records
nothing (docs/contract.md §8): a ``kind: command`` message, a space disagreement, or any message
failing the contract's ingress rules raises ``IngestRejected`` with the matching error code.
Accepted messages are recorded through the Core (dedupe on id); non-duplicates are then routed and
submitted to a lane fire-and-forget, so the doorbell never awaits a decision. With a sequencer
(demo profile), accepted messages are held and recorded later in a deterministic order instead.

Dedupe is kept even when a message's handling later fails: a resend is still dropped. What makes a
lost event visible is not a resend path but the failure recorded through the Core (PPMA#109) — a
`ppma.trigger_failed` ledger event and an explainable NOOP decision.
"""

from collections.abc import Callable, Sequence
from typing import Protocol

from ppma.core.core import EpistemicCore
from ppma.core.triggers import BACKGROUND, EventTrigger
from ppma.runtime.ingress.router import Router
from ppma.runtime.ingress.sequencer import BatchRecordFailed
from ppma.runtime.lanes import LaneItem, Lanes
from ppma_contracts.envelope import Message
from ppma_contracts.errors import COMMANDS_NOT_ACCEPTED, SPACE_MISMATCH, VALIDATION
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.standard import COMMAND_OUTCOME, check_inbound


class IngestRejected(Exception):
    """A batch was rejected as a whole; ``code``/``detail``/``ids`` map to ``ErrorResponse``."""

    def __init__(self, code: str, detail: str, ids: list[str]) -> None:
        self.code = code
        self.detail = detail
        self.ids = ids
        super().__init__(f"{code}: {detail}")


class Admits(Protocol):
    """Holds an accepted message for later recording; ``False`` marks a duplicate."""

    async def admit(self, space: str, message: Message) -> bool: ...


class Doorbell:
    """Validates, records and routes inbound messages (docs/contract.md §8)."""

    def __init__(self, core: EpistemicCore, router: Router, lanes: Lanes) -> None:
        self._core = core
        self._router = router
        self._lanes = lanes
        self.sequencer: Admits | None = None
        self.on_outcome: Callable[[str | None], None] | None = None
        """Told the causation id of every accepted ``command.outcome`` (the demo's owed answers)."""

    async def ingest(self, space: str, batch: MessageBatch) -> IngestResult:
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
            if self.sequencer is not None:
                fresh = await self.sequencer.admit(space, message)
            else:
                fresh = await self.record(space, message)
            if fresh and self.on_outcome is not None and message.type == COMMAND_OUTCOME:
                self.on_outcome(message.causation_id)
            (accepted if fresh else duplicates).append(message.id)
        return IngestResult(accepted=accepted, duplicates=duplicates)

    async def record(self, space: str, message: Message) -> bool:
        """Record one accepted message and route it to a lane; ``False`` if it is a duplicate."""
        result = await self._core.ingest(message)
        if result.duplicate:
            return False
        lane_name = await self._router.route(message)
        if lane_name is not None:
            self._lanes[lane_name].submit_detached(
                LaneItem(trigger=EventTrigger(space=space, seq=result.entry.seq, message=message))
            )
        return True

    async def record_batch(self, space: str, messages: Sequence[Message]) -> None:
        """Record a canonical-ordered batch, then route and submit it (PPMA#168).

        Every message is ingested through the Core in order (dedupe as today) **before** any lane
        item is submitted, so the ledger holds the whole batch ahead of its first member's
        processing and two takes record the same order whatever the model's latency (a replay
        answers at once). Messages routed to the background lane share one batch tag: the batch's
        recorded, background-routed messages in canonical order, so their intake and action run
        once per batch. On a mid-batch failure the messages recorded so far are still submitted
        (tagged with their own recorded batch) and ``BatchRecordFailed`` names them, so none is
        stranded and the sequencer re-holds the rest.
        """
        lanes = {message.id: await self._router.route(message) for message in messages}
        recorded: list[tuple[Message, int]] = []
        try:
            for message in messages:
                result = await self._core.ingest(message)
                if not result.duplicate:
                    recorded.append((message, result.entry.seq))
        except Exception as exc:
            self._submit_batch(space, recorded, lanes)
            raise BatchRecordFailed(tuple(message.id for message, _ in recorded), exc) from exc
        self._submit_batch(space, recorded, lanes)

    def _submit_batch(
        self,
        space: str,
        recorded: Sequence[tuple[Message, int]],
        lanes: dict[str, str | None],
    ) -> None:
        """Submit the recorded batch's lane items, background ones sharing one batch tag."""
        background = tuple(
            message for message, _ in recorded if lanes[message.id] == BACKGROUND.name
        )
        batch = background if len(background) > 1 else ()
        for message, seq in recorded:
            lane_name = lanes[message.id]
            if lane_name is None:
                continue
            self._lanes[lane_name].submit_detached(
                LaneItem(
                    trigger=EventTrigger(
                        space=space,
                        seq=seq,
                        message=message,
                        batch=batch if lane_name == BACKGROUND.name else (),
                    )
                )
            )
