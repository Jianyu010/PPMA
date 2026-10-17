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


@pytest.mark.anyio
async def test_connector_operations_reach_the_bridge_and_name_known_refusals() -> None:
    calls: list[tuple[str, str]] = []
    offer = {
        "app": "gcal",
        "distribution": "ppma-gcal",
        "version": "0.1.0",
        "installed": False,
        "compatible": True,
        "secret": "must-not-cross",
    }

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert "X-PPMA-Owner-Token" not in request.headers
        if request.method == "GET":
            return httpx.Response(200, json=[offer])
        if request.method == "POST":
            return httpx.Response(201, json={**offer, "installed": True})
        return httpx.Response(409, json={"detail": "daemon text"})

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    [listed] = await proxy.connectors()
    assert "must-not-cross" not in listed.model_dump_json()
    assert (await proxy.add_connector("gcal")).installed
    with pytest.raises(BridgeError) as refused:
        await proxy.remove_connector("gcal")
    assert refused.value.status == 409
    assert str(refused.value) == "Unlink this connector before removing it."
    assert calls == [
        ("GET", "/connectors"),
        ("POST", "/connectors/gcal"),
        ("DELETE", "/connectors/gcal"),
    ]


@pytest.mark.anyio
async def test_connector_downloads_report_their_state_and_name_download_refusals() -> None:
    """Download refusals reach the GUI in PPMA's words, not the daemon's (#543)."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connectors/downloads":
            return httpx.Response(200, json={"state": "no_access", "release": "ppma-v1.2.0"})
        status = 502 if request.url.path.endswith("/bad") else 503
        return httpx.Response(status, json={"detail": "daemon text with a token"})

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    state = await proxy.connector_downloads()
    assert (state.state, state.release) == ("no_access", "ppma-v1.2.0")
    for app, status, words in (("bad", 502, "did not verify"), ("gone", 503, "could not download")):
        with pytest.raises(BridgeError) as refused:
            await proxy.add_connector(app)
        assert refused.value.status == status
        assert words in str(refused.value)
        assert "token" not in str(refused.value)
