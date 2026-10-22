"""Async contract client: one method per app-side route (docs/contract.md §8).

A suite app uses this client to talk to a PPMA backend — real or ``ppma serve --profile fake``:
register its manifest (``PUT /v0/apps/{app}/manifest``), report facts
(``POST /v0/spaces/{space}/messages``), consume commands (``GET /v0/spaces/{space}/stream?app=``
as SSE) and report exactly one outcome per command (docs/contract.md §4, §6). Every body is a
``ppma_contracts`` model, so the wire shapes cannot drift from the contract.
"""

import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

import httpx
from pydantic import ValidationError

from ppma_bridge.client.sse import parse_sse
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.explain import Explanation
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    CommandOutcomePayload,
    OutcomePath,
    OutcomeStatus,
)
from ppma_contracts.write_scope import WriteScope, WriteTargetInfo, WriteTargetsReport

LOG = logging.getLogger(__name__)

STREAM_READ_TIMEOUT = 60.0
"""Max silence on the command stream before it counts as dead. PPMA sends an SSE heartbeat
every 15 s (``ppma.api.app`` default), so this must stay well above that; the client's default
``timeout`` applies to every other request."""


@dataclass(frozen=True)
class StreamFrame:
    """One frame off the command stream: the SSE ``id`` (ledger cursor) and its ``Message``.

    The ``id`` is the resume cursor for ``Last-Event-ID`` (docs/contract.md §8); it is not the
    message's own ``id`` (a producer ULID). Apps that must resume the stream persist ``id``.
    """

    id: str | None
    message: Message


@dataclass(frozen=True)
class InvalidStreamFrame:
    """Invalid SSE payload, retaining its cursor for the internal runtime stream."""

    id: str | None


class ContractClient:
    """A generic app-side client for one space, one app id (docs/contract.md §8).

    The client owns its ``httpx.AsyncClient`` unless one is injected (tests pass an
    ``httpx.MockTransport``). It is async-only: the stream loop and the event posts share the
    single connection pool.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        space: str,
        app: str,
        app_version: str = "0.1.0",
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        trust_env: bool = True,
    ) -> None:
        self._space = space
        self._app = app
        self._app_version = app_version
        self._timeout = timeout
        self._owns_client = client is None
        self.stream_connected = False
        self.last_seen_at: datetime | None = None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            transport=transport,
            trust_env=trust_env,
        )

    @property
    def space(self) -> str:
        """The space this client is bound to (every message and command carries it)."""
        return self._space

    @property
    def app(self) -> str:
        """The app id this client is bound to (the target of its command stream)."""
        return self._app

    async def aclose(self) -> None:
        """Close the underlying connection pool (only when this client owns it)."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "ContractClient":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def register_manifest(self, manifest: AppManifest) -> ManifestReceipt:
        """Register ``manifest`` with the backend (``PUT /v0/apps/{app}/manifest``)."""
        response = await self._client.put(
            f"/v0/apps/{manifest.app}/manifest",
            json=manifest.model_dump(mode="json"),
        )
        response.raise_for_status()
        return ManifestReceipt.model_validate(response.json())

    async def report_write_targets(self, targets: Sequence[WriteTargetInfo]) -> WriteScope:
        """Tell PPMA which targets this app's writes could reach, and read their state."""
        response = await self._client.put(
            f"/v0/spaces/{self._space}/write-scope/{self._app}/targets",
            json=WriteTargetsReport(targets=list(targets)).model_dump(mode="json"),
        )
        response.raise_for_status()
        return WriteScope.model_validate(response.json())

    async def write_scope(self) -> WriteScope:
        """Read this app's targets and the owner's switches (``GET /write-scope``)."""
        response = await self._client.get(f"/v0/spaces/{self._space}/write-scope")
        response.raise_for_status()
        return WriteScope.model_validate(response.json())

    async def explain(self, decision_id: str) -> Explanation:
        """Fetch a decision's full basis (``GET /decisions/{decision_id}/explain``)."""
        response = await self._client.get(
            f"/v0/spaces/{self._space}/decisions/{decision_id}/explain"
        )
        response.raise_for_status()
        return Explanation.model_validate(response.json())

    async def post_events(self, events: Sequence[Message]) -> IngestResult:
        """Post a batch of events (``POST /v0/spaces/{space}/messages``), always batch-shaped."""
        batch = MessageBatch(messages=list(events))
        response = await self._client.post(
            f"/v0/spaces/{self._space}/messages",
            json=batch.model_dump(mode="json"),
        )
        response.raise_for_status()
        return IngestResult.model_validate(response.json())

    async def stream_frames(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[StreamFrame]:
        """Yield only validated frames, preserving the public Message-typed contract."""
        async for frame in self._stream_frames_with_invalid(last_event_id=last_event_id):
            if isinstance(frame, StreamFrame):
                yield frame

    async def _stream_frames_with_invalid(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[StreamFrame | InvalidStreamFrame]:
        """Preserve invalid frame cursors for the SDK without widening the public API."""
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
                    except ValidationError:
                        # Expose the cursor to the runtime so a malformed frame cannot
                        # trap reconnects at the same Last-Event-ID indefinitely.
                        LOG.error("discarding invalid command stream frame id=%r", event.id)
                        yield InvalidStreamFrame(id=event.id)
                        continue
                    yield StreamFrame(id=event.id, message=message)
        finally:
            self.stream_connected = False

    async def _observed_lines(self, response: httpx.Response) -> AsyncIterator[str]:
        """Count heartbeat comments too: a quiet stream is still connected."""
        async for line in response.aiter_lines():
            self.last_seen_at = datetime.now(UTC)
            yield line

    async def stream_commands(self, *, last_event_id: str | None = None) -> AsyncIterator[Message]:
        """Yield PPMA-originated messages for this app (``GET /stream?app=``)."""
        async for frame in self.stream_frames(last_event_id=last_event_id):
            yield frame.message

    async def report_outcome(
        self,
        command: Message,
        *,
        status: OutcomeStatus,
        path: OutcomePath,
        result: Any = None,
        detail: str | None = None,
        modified_args: dict[str, Any] | None = None,
    ) -> IngestResult:
        """Report the single outcome of ``command`` (``command.outcome``, docs/contract.md §4)."""
        payload = CommandOutcomePayload(
            status=status,
            path=path,
            result=result,
            detail=detail,
            modified_args=modified_args,
        )
        outcome = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=COMMAND_OUTCOME,
            space=self._space,
            source=Source(app=self._app, app_version=self._app_version),
            occurred_at=datetime.now(UTC),
            causation_id=command.id,
            payload=payload.model_dump(mode="json"),
        )
        return await self.post_events([outcome])
