"""Proxy configuration cannot redirect north traffic or disable TLS verification."""

import httpx
import pytest
from ppma_bridge.google.transport import google_transport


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
    with pytest.raises(ValueError, match="PPMA_GOOGLE_PROXY") as exc:
        google_transport("https://www.googleapis.com/calendar/v3")
    assert "private-secret" not in str(exc.value)
