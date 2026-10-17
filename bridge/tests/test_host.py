"""The management process has its own credential and exposes no browser or remote surface."""

from pathlib import Path

import httpx
import pytest
from ppma_bridge.host import create_host
from ppma_bridge.service import BridgeService

KEY = "isolated-bridge-management-credential-" * 2


@pytest.mark.anyio
async def test_host_requires_own_key_and_local_nonbrowser_request(tmp_path: Path) -> None:
    host = create_host(BridgeService(tmp_path / "links.json", tmp_path / "native"), KEY)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787",
        transport=httpx.ASGITransport(app=host),
    ) as client:
        for header in ({}, {"Authorization": "Bearer owner-token"}, {"Authorization": KEY}):
            assert (await client.get("/apps", headers=header)).status_code == 401
        headers = {"Authorization": f"Bearer {KEY}"}
        response = await client.get("/apps", headers=headers)
        assert response.status_code == 200
        assert response.json() == []
        assert response.headers["cache-control"] == "no-store"
        assert (
            await client.get("/apps", headers={**headers, "Origin": "http://127.0.0.1"})
        ).status_code == 403
        assert (
            await client.get("/apps", headers={**headers, "Host": "foreign.test"})
        ).status_code == 403
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787",
        transport=httpx.ASGITransport(app=host, client=("192.168.1.5", 1111)),
    ) as client:
        assert (await client.get("/health", headers=headers)).status_code == 403
