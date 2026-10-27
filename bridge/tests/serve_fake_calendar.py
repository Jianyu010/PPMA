"""Separate Bridge fixture with the real SDK, encrypted fake credentials and fake upstream."""

import argparse
import asyncio
import base64
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from ppma_bridge.catalog import Catalog, configure
from ppma_bridge.connector_specs import ConnectorDefinition, ConnectorSpec, oauth_account
from ppma_bridge.google.auth import CALENDAR_SCOPE, GMAIL_SCOPE
from ppma_bridge.host import create_host
from ppma_bridge.local import discovery_root
from ppma_bridge.sdk.dialogs import NullAsker
from ppma_bridge.service import BridgeService
from ppma_bridge.vault import Vault

from ppma_conformance.fake_calendar import FAKE_TOKEN, FAKE_WEBHOOK
from ppma_conformance.fake_gmail import TOKEN as GMAIL_TOKEN


class FakeTokens:
    allows_loopback = True

    def __init__(self, vault: Vault, name: str) -> None:
        self.vault = vault
        self.name = name

    async def token(self, *, force: bool = False) -> str:
        return str(self.vault.get(self.name)["access_token"])


async def serve(directory: Path, port: int, upstream: str, gmail_upstream: str | None) -> None:
    parts = urlsplit(upstream)
    if parts.scheme != "http" or parts.hostname != "127.0.0.1":
        raise ValueError("this fixture only accepts a loopback fake upstream")
    # Test-only key injection; the operational CLI always requires the OS keyring.
    vault = Vault(directory / "vault", master_key=base64.urlsafe_b64encode(bytes(range(32))))
    name = oauth_account("calendar-test", "gcal")
    vault.put(
        name,
        {
            "access_token": FAKE_TOKEN,
            "refresh_token": "fake-refresh",
            "client_id": "test-client",
            "client_secret": "fake-client-secret",
            "expires_at": time.time() + 3600,
            "scopes": [CALENDAR_SCOPE],
            "test_account": True,
        },
    )
    configure(
        directory,
        "gcal",
        ConnectorSpec(
            account="calendar-test", test_account=True, api_url=upstream, poll_interval=1
        ),
    )
    if gmail_upstream is not None:
        parts = urlsplit(gmail_upstream)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1":
            raise ValueError("this fixture only accepts loopback fake upstreams")
        vault.put(
            oauth_account("gmail-test", "gmail"),
            {
                "access_token": GMAIL_TOKEN,
                "refresh_token": "fake-gmail-refresh",
                "client_id": "test-client",
                "client_secret": "fake-client-secret",
                "expires_at": time.time() + 3600,
                "scopes": [GMAIL_SCOPE],
                "test_account": True,
            },
        )
        configure(
            directory,
            "gmail",
            ConnectorSpec(
                account="gmail-test",
                test_account=True,
                api_url=gmail_upstream,
                poll_interval=1,
            ),
        )

    def tokens(definition: ConnectorDefinition, spec: ConnectorSpec, store: Vault) -> FakeTokens:
        return FakeTokens(store, oauth_account(spec.account, definition.manifest().app))

    catalog = Catalog(
        directory, asker=NullAsker(), vault=vault, tokens=tokens, webhook_key=FAKE_WEBHOOK
    )
    app = create_host(
        BridgeService(directory / "links.json", discovery_root()), os.environ["PPMA_BRIDGE_TOKEN"]
    )

    @app.get("/_test/{app_id}")
    async def state(app_id: str) -> dict[str, object]:
        hosted = catalog.hosts.get(app_id)
        if hosted is None:
            return {"ready": False}
        with hosted.runtime.transaction() as conn:
            echoes = (
                [dict(row) for row in conn.execute("SELECT * FROM gcal_echoes").fetchall()]
                if app_id == "gcal"
                else []
            )
            row = conn.execute("SELECT COUNT(*) FROM outbox").fetchone()
        return {
            "ready": True,
            "address": hosted.address,
            "echoes": echoes,
            "outbox_pending": int(row[0]),
            "linked": hosted.pairing.connection is not None,
            "stream_connected": hosted.pairing.client is not None
            and hosted.pairing.client.stream_connected,
        }

    manager = asyncio.create_task(catalog.run())
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="error")
    )
    try:
        await server.serve()
    finally:
        manager.cancel()
        await asyncio.gather(manager, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--gmail-upstream")
    args = parser.parse_args()
    asyncio.run(serve(args.data_dir, args.port, args.upstream, args.gmail_upstream))
