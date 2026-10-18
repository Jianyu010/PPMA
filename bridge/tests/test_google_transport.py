"""Proxy configuration cannot redirect north traffic or disable TLS verification."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from ppma_bridge.google import transport as transport_module
from ppma_bridge.google.auth import CALENDAR_SCOPE, AuthorizationError, GoogleAuth
from ppma_bridge.google.http import GoogleHTTP
from ppma_bridge.google.oauth import UNREACHABLE, UNUSABLE, authorize
from ppma_bridge.google.transport import ProxyConfigError, google_transport
from ppma_bridge.vault import Vault


def test_google_proxy_ignores_the_environment_and_is_never_used_for_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    assert google_transport("https://oauth2.googleapis.com/token") is None
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "http://127.0.0.1:9")
    assert google_transport("http://127.0.0.1:8765") is None
    assert google_transport("https://example.com") is None


@pytest.mark.anyio
async def test_google_proxy_creates_verified_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "http://127.0.0.1:9")
    transport = google_transport("https://oauth2.googleapis.com/token")
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    await transport.aclose()


def test_bad_google_proxy_does_not_leak_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "socks5://user:private-secret@localhost:9")
    with pytest.raises(ProxyConfigError, match="PPMA_GOOGLE_PROXY") as exc:
        google_transport("https://www.googleapis.com/calendar/v3")
    assert "private-secret" not in str(exc.value)


@pytest.mark.anyio
async def test_bad_proxy_remains_a_config_error_in_refresh_and_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "socks5://user:secret@localhost:9")
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    vault.put(
        "test",
        {
            "access_token": "fake",
            "refresh_token": "fake-refresh",
            "client_id": "fake-client",
            "client_secret": "fake-secret",
            "expires_at": 0,
            "scopes": [CALENDAR_SCOPE],
            "test_account": True,
        },
    )
    auth = GoogleAuth(vault, "test", CALENDAR_SCOPE)
    with pytest.raises(ProxyConfigError, match="PPMA_GOOGLE_PROXY"):
        await auth.token(force=True)
    http = GoogleHTTP("https://www.googleapis.com/calendar/v3", auth, api_path="/calendar/v3")
    with pytest.raises(ProxyConfigError, match="PPMA_GOOGLE_PROXY"):
        await http.request("GET", "/calendars/primary/events")


@pytest.mark.anyio
async def test_bad_proxy_is_rejected_before_browser_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "socks5://user:secret@localhost:9")
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "fake", "client_secret": "fake"}}))
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    opened: list[str] = []
    with pytest.raises(ProxyConfigError, match="PPMA_GOOGLE_PROXY"):
        await authorize(
            client,
            vault,
            "test",
            CALENDAR_SCOPE,
            test_account=True,
            browser=opened.append,
        )
    assert opened == []


@pytest.mark.anyio
async def test_without_ppma_google_proxy_google_goes_through_the_system_proxy() -> None:
    # The owner's network reaches Google only through the macOS system proxy (#709).
    asked: list[str] = []

    def system(host: str) -> str:
        asked.append(host)
        return "http://127.0.0.1:7897"

    transport = google_transport("https://oauth2.googleapis.com/token", system=system)
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    await transport.aclose()
    assert asked == ["oauth2.googleapis.com"]
    # Loopback and other hosts never ask the system proxy.
    assert google_transport("http://127.0.0.1:8765", system=system) is None
    assert google_transport("https://example.com", system=system) is None
    assert asked == ["oauth2.googleapis.com"]


def test_the_system_proxy_is_looked_up_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport_module, "system_proxy", lambda host: None)
    assert google_transport("https://gmail.googleapis.com/gmail/v1") is None
    monkeypatch.setattr(transport_module, "system_proxy", lambda host: "http://127.0.0.1:7897")
    assert isinstance(
        google_transport("https://gmail.googleapis.com/gmail/v1"), httpx.AsyncHTTPTransport
    )


def test_explicit_and_direct_settings_win_over_the_system_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def system(host: str) -> str:
        raise AssertionError("the system proxy must not be read")

    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "direct")
    assert google_transport("https://oauth2.googleapis.com/token", system=system) is None
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "http://127.0.0.1:9")
    assert isinstance(
        google_transport("https://oauth2.googleapis.com/token", system=system),
        httpx.AsyncHTTPTransport,
    )


@pytest.mark.parametrize("found", ["socks5://127.0.0.1:7897", "http://", "http://h:99999", "x"])
def test_an_unusable_system_proxy_connects_directly(found: str) -> None:
    assert google_transport("https://oauth2.googleapis.com/token", system=lambda h: found) is None


def _callback_browser(url: str) -> None:
    query = parse_qs(urlsplit(url).query)
    with httpx.Client(trust_env=False, timeout=5) as local:
        local.get(query["redirect_uri"][0], params={"state": query["state"][0], "code": "c"})


CLIENT = {"installed": {"client_id": "fake", "client_secret": "fake"}}


@pytest.mark.anyio
async def test_a_network_failure_says_google_was_not_reached(tmp_path: Path) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(AuthorizationError) as error:
        await authorize(
            CLIENT,
            vault,
            "test",
            CALENDAR_SCOPE,
            test_account=True,
            browser=_callback_browser,
            transport=httpx.MockTransport(unreachable),
        )
    assert str(error.value) == UNREACHABLE
    assert "oauth2.googleapis.com" in UNREACHABLE
    assert "proxy" in UNREACHABLE
    assert len(UNREACHABLE) <= 300


@pytest.mark.anyio
async def test_only_a_bad_token_answer_says_unusable_credentials(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(AuthorizationError) as error:
        await authorize(
            CLIENT,
            vault,
            "test",
            CALENDAR_SCOPE,
            test_account=True,
            browser=_callback_browser,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
        )
    assert str(error.value) == UNUSABLE


@pytest.mark.anyio
async def test_a_refresh_that_cannot_reach_google_says_so(tmp_path: Path) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    vault.put(
        "test",
        {
            "access_token": "fake",
            "refresh_token": "fake-refresh",
            "client_id": "fake-client",
            "client_secret": "fake-secret",
            "expires_at": 0,
            "scopes": [CALENDAR_SCOPE],
            "test_account": True,
        },
    )
    auth = GoogleAuth(vault, "test", CALENDAR_SCOPE, transport=httpx.MockTransport(unreachable))
    with pytest.raises(AuthorizationError, match="could not reach Google"):
        await auth.token(force=True)


def test_a_system_proxy_lookup_is_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The OS read blocks, so it is not repeated on every Google call (review of #710).
    monkeypatch.undo()
    monkeypatch.setattr(transport_module, "_cache", {})
    reads: list[str] = []

    def read(host: str) -> str:
        reads.append(host)
        return "http://127.0.0.1:7897"

    monkeypatch.setattr(transport_module, "_read_system_proxy", read)
    assert transport_module.system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7897"
    assert transport_module.system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7897"
    assert reads == ["oauth2.googleapis.com"]
    monkeypatch.setattr(transport_module, "CACHE_SECONDS", -1.0)
    transport_module._cache.clear()
    transport_module.system_proxy("gmail.googleapis.com")
    transport_module.system_proxy("gmail.googleapis.com")
    assert reads == ["oauth2.googleapis.com", "gmail.googleapis.com", "gmail.googleapis.com"]


@pytest.mark.anyio
@pytest.mark.parametrize("status", [407, 502, 503, 504])
async def test_a_proxy_error_status_says_google_was_not_reached(
    tmp_path: Path, status: int
) -> None:
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(AuthorizationError) as error:
        await authorize(
            CLIENT,
            vault,
            "test",
            CALENDAR_SCOPE,
            test_account=True,
            browser=_callback_browser,
            transport=httpx.MockTransport(lambda request: httpx.Response(status)),
        )
    assert str(error.value) == UNREACHABLE
    vault.put(
        "test",
        {
            "access_token": "fake",
            "refresh_token": "fake-refresh",
            "client_id": "fake-client",
            "client_secret": "fake-secret",
            "expires_at": 0,
            "scopes": [CALENDAR_SCOPE],
            "test_account": True,
        },
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    auth = GoogleAuth(vault, "test", CALENDAR_SCOPE, transport=transport)
    with pytest.raises(AuthorizationError, match="could not reach Google"):
        await auth.token(force=True)
