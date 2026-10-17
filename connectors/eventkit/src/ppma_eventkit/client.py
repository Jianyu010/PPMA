"""The app side of the north contract, just what this connector needs (docs/contract.md §8).

Register the manifest, post events, read the command stream (SSE) with its resume cursor.
A temporary home: #391's App SDK replaces it.
"""

import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from ppma_contracts.envelope import Message
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import AppManifest

logger = logging.getLogger(__name__)

STREAM_READ_TIMEOUT = 60.0
"""PPMA sends a heartbeat every 15 s; this much silence means the stream is dead."""


@dataclass(frozen=True)
class Frame:
    """One message off the stream and its SSE ``id`` (the resume cursor)."""

    cursor: str | None
    message: Message | None
    """``None`` when the frame could not be read; its cursor still moves the stream on."""


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str | None, str]]:
    """Yield ``(id, data)`` per SSE event; comments (heartbeats) and other fields are skipped."""
    event_id: str | None = None
    data: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield event_id, "\n".join(data)
            event_id, data = None, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "id":
            event_id = value
        elif name == "data":
            data.append(value)
    if data:
        yield event_id, "\n".join(data)


class ContractClient:
    """One app, one space, one bearer token."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        space: str,
        app: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.space = space
        self.app = app
        self.connected = False
        self.last_seen_at: datetime | None = None
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def register_manifest(self, manifest: AppManifest) -> None:
        response = await self._http.put(
            f"/v0/apps/{manifest.app}/manifest", json=manifest.model_dump(mode="json")
        )
        response.raise_for_status()

    async def post(self, messages: Sequence[Message]) -> IngestResult:
        batch = MessageBatch(messages=list(messages))
        response = await self._http.post(
            f"/v0/spaces/{self.space}/messages", json=batch.model_dump(mode="json")
        )
        response.raise_for_status()
        return IngestResult.model_validate(response.json())

    async def frames(self, cursor: str | None) -> AsyncIterator[Frame]:
        """Messages PPMA sends this app, from just after ``cursor``."""
        headers = {"Last-Event-ID": cursor} if cursor else {}
        try:
            async with self._http.stream(
                "GET",
                f"/v0/spaces/{self.space}/stream",
                params={"app": self.app},
                headers=headers,
                timeout=httpx.Timeout(10.0, read=STREAM_READ_TIMEOUT),
            ) as response:
                response.raise_for_status()
                self.connected = True
                async for event_id, data in parse_sse(self._seen(response)):
                    try:
                        message: Message | None = Message.model_validate_json(data)
                    except ValueError as exc:
                        # Skipping it beats replaying it forever; PPMA records the silence.
                        logger.error("Skipping an unreadable stream frame %s (%s).", event_id, exc)
                        message = None
                    yield Frame(event_id, message)
        finally:
            self.connected = False

    async def _seen(self, response: httpx.Response) -> AsyncIterator[str]:
        async for line in response.aiter_lines():
            self.last_seen_at = datetime.now(UTC)
            yield line
