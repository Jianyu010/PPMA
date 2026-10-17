"""Pairing through the App SDK, with one unreadable stream frame skipped (PPMA#430, #550).

``NativePairing`` advertises this connector so PPMA's bridge can link it, and runs the App SDK
runtime on the handed-over client. The one change is the client: the SDK reconnects forever on a
frame it cannot parse (#550), so a subclass drops just that frame and keeps the stream moving.
"""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
from ppma_bridge.client import ContractClient, StreamFrame, parse_sse
from ppma_bridge.sdk.pairing import Connection, NativePairing

from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

STREAM_READ_TIMEOUT = 60.0
"""Max stream silence before it counts as dead (PPMA's heartbeat is every 15 s)."""


class SkippingClient(ContractClient):
    """A contract client that drops an unreadable frame instead of failing the whole stream."""

    # Remove with #550.
    async def stream_frames(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[StreamFrame]:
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
                    except ValueError:
                        logger.error("Skipping an unreadable stream frame %s", event.id)
                        continue
                    yield StreamFrame(id=event.id, message=message)
        finally:
            self.stream_connected = False


class Pairing(NativePairing):
    """The SDK pairing; its client skips an unreadable frame (#550)."""

    def _client_for(self, body: Connection) -> ContractClient:
        return SkippingClient(
            body.ppma_url,
            body.token.get_secret_value(),
            space=body.space,
            app=self.manifest.app,
            app_version=self.manifest.version,
            trust_env=False,
        )
