"""Proxy configuration cannot redirect north traffic or disable TLS verification."""

import json
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from ppma_bridge.google.auth import CALENDAR_SCOPE, GoogleAuth
from ppma_bridge.google.http import GoogleHTTP
from ppma_bridge.google.oauth import authorize
from ppma_bridge.google.transport import ProxyConfigError, google_transport
from ppma_bridge.vault import Vault


def test_google_proxy_is_explicit_and_never_used_for_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("PPMA_GOOGLE_PROXY", raising=False)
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
