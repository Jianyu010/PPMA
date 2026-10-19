"""The PPMA-side proxy forwards explicit management operations and strips unknown fields."""

import json

import httpx
import pytest

from ppma.api.app_links import AccountRequest, LinkRequest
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
async def test_account_connect_forwards_the_client_and_names_known_refusals() -> None:
    seen: list[httpx.Request] = []
    status = {
        "app": "gcal",
        "state": "waiting",
        "account": "personal",
        "has_client": False,
        "url": "https://accounts.google.com/o/oauth2/v2/auth?state=s",
        "token": "must-not-cross",
    }

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/connectors/gmail/account":
            return httpx.Response(422, json={"detail": "daemon text"})
        if request.method == "GET":
            return httpx.Response(200, json={**status, "url": "https://evil.example/"})
        return httpx.Response(202, json=status)

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    client = {"installed": {"client_id": "id", "client_secret": "secret"}}
    started = await proxy.connect_account(
        "gcal", AccountRequest(account="personal", test_account=True, client=client)
    )
    assert started.state == "waiting"
    assert started.url is not None
    assert started.url.startswith("https://accounts.google.com/")
    assert "must-not-cross" not in started.model_dump_json()
    assert json.loads(seen[-1].content) == {
        "account": "personal",
        "test_account": True,
        "client": client,
    }
    assert seen[-1].url.path == "/connectors/gcal/account"
    # Only Google's own sign-in page is ever handed to the GUI as a link.
    assert (await proxy.account("gcal")).url is None
    with pytest.raises(BridgeError) as refused:
        await proxy.account("gmail")
    assert refused.value.status == 422
    assert "daemon text" not in str(refused.value)


@pytest.mark.anyio
async def test_connector_downloads_report_their_state_and_name_download_refusals() -> None:
    """Download refusals reach the GUI in PPMA's words, not the daemon's (#543)."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connectors/downloads":
            return httpx.Response(200, json={"state": "no_access", "release": "ppma-v1.2.0"})
        if request.url.path.endswith("/down"):
            raise httpx.ConnectError("bridge restarting")
        status = 424 if request.url.path.endswith("/bad") else 503
        return httpx.Response(status, json={"detail": "daemon text with a token"})

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    state = await proxy.connector_downloads()
    assert (state.state, state.release) == ("no_access", "ppma-v1.2.0")
    # An unreachable bridge is the proxy's own 502, never a failed verification.
    with pytest.raises(BridgeError) as down:
        await proxy.add_connector("down")
    assert down.value.status == 502
    assert "verify" not in str(down.value)
    for app, status, words in (("bad", 424, "did not verify"), ("gone", 503, "could not download")):
        with pytest.raises(BridgeError) as refused:
            await proxy.add_connector(app)
        assert refused.value.status == status
        assert words in str(refused.value)
        assert "token" not in str(refused.value)


@pytest.mark.anyio
async def test_removing_during_a_sign_in_names_why() -> None:
    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    proxy = BridgeProxy(
        endpoint,
        transport=httpx.MockTransport(lambda _: httpx.Response(423, json={"detail": "daemon"})),
    )
    with pytest.raises(BridgeError) as refused:
        await proxy.remove_connector("gcal")
    assert refused.value.status == 423
    assert str(refused.value) == (
        "A sign-in to this connector is still running. Cancel it, then remove the connector."
    )


@pytest.mark.anyio
async def test_cancelling_a_sign_in_reaches_the_bridge() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/connectors/gmail/account":
            return httpx.Response(404, json={"detail": "daemon"})
        return httpx.Response(
            200,
            json={"app": "gcal", "state": "none", "has_client": True, "url": "https://evil/"},
        )

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "host-key"

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(handler))
    status = await proxy.cancel_account("gcal")
    assert (status.state, status.url) == ("none", None)
    assert (seen[-1].method, seen[-1].url.path) == ("DELETE", "/connectors/gcal/account")
    with pytest.raises(BridgeError) as refused:
        await proxy.cancel_account("gmail")
    assert str(refused.value) == "Add this connector before connecting its account."


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, "No PPMA-compatible App was discovered"),
        (422, "Invalid local App address"),
        (401, "management credential was rejected"),
        (403, "Bridge rejected this management request"),
        (502, "pairing handshake failed"),
    ],
)
async def test_link_refusals_explain_safe_next_steps_without_leaking_bridge_body(
    status: int, expected: str
) -> None:
    """The address field is not a generic URL connect; missing discovery is actionable."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "bridge-key"

    secret = "bridge-private-key-should-not-be-shown"
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"detail": secret})

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    with pytest.raises(BridgeError) as caught:
        await proxy.link(
            LinkRequest(address="http://127.0.0.1:8801"), "http://localhost:8765", "owner"
        )
    assert caught.value.status == status
    assert expected in str(caught.value)
    assert secret not in str(caught.value)
    assert seen[0].url.path == "/apps"
    assert seen[0].headers["X-PPMA-URL"] == "http://127.0.0.1:8765"
    assert seen[0].headers["X-PPMA-Owner-Token"] == "owner"
    assert json.loads(seen[0].content) == {"candidate_id": None, "address": "http://127.0.0.1:8801"}


@pytest.mark.anyio
async def test_link_unknown_bridge_failure_is_still_credential_free() -> None:
    """Unknown daemon statuses retain the generic error rather than echoing its text."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "bridge-key"

    proxy = BridgeProxy(
        endpoint,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(418, json={"detail": "do not expose this token"})
        ),
    )
    with pytest.raises(BridgeError) as caught:
        await proxy.link(
            LinkRequest(address="http://127.0.0.1:8801"), "http://localhost:8765", "owner"
        )
    assert caught.value.status == 418
    assert str(caught.value) == "Bridge refused the management operation."


@pytest.mark.anyio
async def test_link_bridge_transport_failure_is_not_reported_as_app_pairing() -> None:
    """A dead Bridge is different from a reachable Bridge rejecting the app handshake."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "bridge-key"

    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private local address", request=request)

    proxy = BridgeProxy(endpoint, transport=httpx.MockTransport(unavailable))
    with pytest.raises(BridgeError) as caught:
        await proxy.link(
            LinkRequest(address="http://127.0.0.1:8801"), "http://localhost:8765", "owner"
        )
    assert caught.value.status == 502
    assert str(caught.value) == "Bridge is unavailable or returned an invalid response."
    assert "private local address" not in str(caught.value)


@pytest.mark.anyio
async def test_link_invalid_ppma_origin_keeps_proxy_validation_error() -> None:
    """A bad owner origin must not be confused with the app address."""

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "bridge-key"

    proxy = BridgeProxy(
        endpoint, transport=httpx.MockTransport(lambda _: httpx.Response(201, json={}))
    )
    with pytest.raises(BridgeError) as caught:
        await proxy.link(
            LinkRequest(address="http://127.0.0.1:8801"), "https://elsewhere.example", "owner"
        )
    assert caught.value.status == 422
    assert str(caught.value) == "Bridge management requires a local HTTP address."
