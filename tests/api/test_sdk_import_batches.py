"""SDK batch retries against the real PPMA HTTP ingress: lost responses never duplicate events."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ImportItem, ManualClock

from ppma.bootstrap import build
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.api.system_helpers import ledger_of


class LoseFirstReceipt(httpx.AsyncBaseTransport):
    def __init__(self, app: Any) -> None:
        self._transport = httpx.ASGITransport(app=app)
        self.receipts: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._transport.handle_async_request(request)
        if request.url.path.endswith("/messages"):
            self.receipts.append(json.loads(await response.aread()))
            if len(self.receipts) == 1:
                await response.aclose()
                raise httpx.ReadError(
                    "response lost after PPMA accepted the batch", request=request
                )
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


@pytest.mark.anyio
async def test_lost_batch_receipt_is_deduped_by_real_ingress(tmp_path: Path) -> None:
    app = build("fake")
    clock = ManualClock(datetime(2026, 10, 18, 1, 0, tzinfo=UTC))
    manifest = AppManifest(
        app="demo",
        version="0.1.0",
        display_name="Demo",
        emits=(
            EventTypeDecl(
                type="demo.history_seen",
                description="Historical observation.",
                payload_schema={"type": "object"},
            ),
        ),
    )
    transport = LoseFirstReceipt(app)
    async with (
        app.router.lifespan_context(app),
        ContractClient(
            "http://ppma.test",
            "dev-demo",
            space="s",
            app="demo",
            transport=transport,
        ) as client,
    ):
        await client.register_manifest(manifest)
        runtime = AppRuntime(manifest, client, tmp_path / "outbox.db", clock=clock)
        try:
            session = await runtime.emit_import(
                "history",
                [
                    ImportItem(
                        type="demo.history_seen",
                        payload={"index": index},
                        occurred_at=clock.now() - timedelta(days=2, seconds=index),
                    )
                    for index in range(101)
                ],
            )
            assert await runtime.deliver_outbox() == 0
            assert len(runtime._store.pending_messages()) == 103
            assert await runtime.deliver_outbox() == 103
            assert [len(receipt["accepted"]) for receipt in transport.receipts] == [100, 0, 3]
            assert len(transport.receipts[1]["duplicates"]) == 100
            recorded = [
                row.message
                for row in await ledger_of(app).read("s", limit=1000)
                if row.message.source.app == "demo"
            ]
            assert [message.id for message in recorded] == [m.id for m in session.messages]
            assert [message.occurred_at for message in recorded] == [
                m.occurred_at for m in session.messages
            ]
            assert runtime._store.pending_messages() == []
        finally:
            runtime.close()
