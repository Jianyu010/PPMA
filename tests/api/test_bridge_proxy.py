"""The PPMA-side proxy forwards explicit management operations and strips unknown fields."""

import httpx
import pytest

from ppma.api.app_links import LinkRequest
from ppma.api.bridge_proxy import BridgeError, BridgeProxy


@pytest.mark.anyio
async def test_proxy_does_not_forward_or_return_extra_credentials() -> None:
    owner = "test-owner"
    calls: list[httpx.Request] = []

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer host-key"
        data = {
            "app_id": "demo",
            "name": "Demo",
            "shares": [],
            "contract_version": "0.4.0",
            "linked_at": "2026-10-17T00:00:00Z",
            "third_party_token": "must-not-cross",
        }
        return httpx.Response(
            201 if request.method == "POST" else 200,
            json=data if request.method == "POST" else [data],
        )

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    listed = await proxy.list_links()
    assert "third_party_token" not in listed[0].model_dump()
    assert "X-PPMA-Owner-Token" not in calls[-1].headers
    linked = await proxy.link(LinkRequest(candidate_id="demo"), "http://127.0.0.1:8765", owner)
    assert "must-not-cross" not in linked.model_dump_json()
    assert calls[-1].headers["X-PPMA-Owner-Token"] == owner
    assert calls[-1].headers["X-PPMA-URL"] == "http://127.0.0.1:8765"


@pytest.mark.anyio
async def test_invalid_host_response_is_a_safe_proxy_error() -> None:
    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    for response in (
        httpx.Response(200, json={"token": "secret"}),
        httpx.Response(500, text="secret upstream response"),
    ):
        proxy = BridgeProxy(
            endpoint, transport=httpx.MockTransport(lambda request, reply=response: reply)
        )
        with pytest.raises(BridgeError) as caught:
            await proxy.list_links()
        assert "secret" not in str(caught.value)
