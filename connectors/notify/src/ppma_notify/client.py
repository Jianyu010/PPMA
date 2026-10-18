"""A contract client that survives one unreadable stream frame (App SDK rule 1, #548).

The SDK's stream loop reconnects on *any* error, so a single frame PPMA sends that this client
cannot parse (for example a message type newer than the pinned contract) would reconnect forever.
Until the SDK skips such frames itself (#550), this client drops the unreadable frame, logs it at
ERROR and keeps reading; the next good frame's id moves the stored cursor past it.

Remove with #550.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
from ppma_bridge.client import ContractClient, StreamFrame, parse_sse

from ppma_contracts.envelope import Message

LOG = logging.getLogger("ppma_notify.client")

STREAM_READ_TIMEOUT = 60.0
"""Max silence on the command stream before it counts as dead (above PPMA's 15 s heartbeat)."""


class SkippingContractClient(ContractClient):
    """A :class:`ContractClient` that logs and skips a frame it cannot parse. Remove with #550."""

    async def stream_frames(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[StreamFrame]:
        """Yield PPMA frames, skipping any whose ``Message`` does not validate."""
        headers = {"Last-Event-ID": last_event_id} if last_event_id is not None else {}
        try:
            async with self._client.stream(
                "GET",
                f"/v0/spaces/{self._space}/stream",
                params={"app": self._app},
                headers=headers,
                timeout=httpx.Timeout(self._timeout, read=STREAM_READ_TIMEOUT),
            ) as response:
                response.raise_for_status()
                self.stream_connected = True
                self.last_seen_at = datetime.now(UTC)
                async for event in parse_sse(self._observed_lines(response)):
                    try:
                        message = Message.model_validate_json(event.data)
                    except ValueError as exc:
                        LOG.error("Skipping an unreadable stream frame %s: %s", event.id, exc)
                        continue
                    yield StreamFrame(id=event.id, message=message)
        finally:
            self.stream_connected = False
