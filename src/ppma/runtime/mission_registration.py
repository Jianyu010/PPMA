"""The doorbell's registration half: wake the durable mission-input scan (§14.1, §14.2).

Recording a message is a fact with two independent consumer obligations: the normal Core consumer
(router, intake filters, lane) and the mission consumer (matching committed routes, then
registering durable input). :class:`~ppma.runtime.mission_delivery.MissionDelivery` serves the
delivery half — it moves committed send intents out. This module serves the producer half: it tells
the Host that a message was recorded, and the Host runs one bounded registration pass in
:class:`~ppma.core.facade.mission_inputs.MissionInputRegistration` over the committed ledger.

The signal is only a wake-up, never the input itself. Nothing here copies an event, reads a
message's content, or decides what matches: the route's committed cursor is the durable position
and the pass re-reads the ledger from it, so a wake lost to a crash costs nothing and a wake
delivered twice registers nothing twice. It is also why this class needs no transport at all: with
no Missions peer wired the inputs are still registered (and stay pending), which is the whole
point of the pending path (§6.2).

It never awaits anything in ``ingest_recorded`` and never calls a model, so the doorbell's own
latency never depends on missions (§14.2).
"""

from __future__ import annotations

import asyncio
import logging

from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)


class MissionRegistration:
    """Told after the doorbell records a message; wakes the durable registration scan (§14.2)."""

    def __init__(self) -> None:
        # Created here, not on the first wait: the doorbell may record a message before the drain
        # reaches ``wait_for_wake``, and a signal that arrived then must not be dropped.
        self._wake = asyncio.Event()
        self._woken = 0

    @property
    def woken(self) -> int:
        """How many recordings woke the scan; observability only, never correctness."""
        return self._woken

    def ingest_recorded(self, space: str, message: Message, seq: int) -> None:
        """Note one recorded message and return immediately, without blocking the doorbell.

        The wake carries no content: the pass reads the committed ledger from each route's cursor,
        so what this call observes can only make the scan run sooner, never change what it records.
        """
        logger.debug("mission registration woken by %s at seq %s in %s", message.id, seq, space)
        self._wake.set()
        self._woken += 1

    async def wait_for_wake(self) -> None:
        """Block until the doorbell records a message; the committed cursor is the real source.

        The event exists from construction and is cleared only once a wait consumes it, so a
        recording made before this first call still wakes the caller instead of waiting for a
        signal that need never come.
        """
        await self._wake.wait()
        self._wake.clear()
