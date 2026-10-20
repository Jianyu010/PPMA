"""Windows WinINET Google proxy regression; all tests are offline (#709)."""

import sys
import urllib.request

import httpx
import pytest
from ppma_bridge.google import transport as module

# The shared bridge conftest disables all OS proxy reads. Restore this function
# only for these Windows-specific tests, while stubbing the actual registry APIs.
REAL_SYSTEM_PROXY = module.system_proxy


@pytest.fixture(autouse=True)
def isolated_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PPMA_GOOGLE_PROXY", raising=False)
    monkeypatch.setattr(module, "_cache", {})


def _registry(
    monkeypatch: pytest.MonkeyPatch, proxies: dict[str, str], *, bypass: bool = False
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(module, "system_proxy", REAL_SYSTEM_PROXY)
    # CPython exports these only on Windows; provide stubs on a Linux CI runner.
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: proxies, raising=False)
    monkeypatch.setattr(urllib.request, "proxy_bypass_registry", lambda host: bypass, raising=False)


def test_windows_reads_wininet_https_proxy_not_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted-env:9999")
    _registry(monkeypatch, {"https": "https://127.0.0.1:7890"})
    assert module.system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7890"
    assert module.system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7890"


def test_windows_prefers_https_and_falls_back_to_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(
        monkeypatch,
        {"https": "https://127.0.0.1:7891", "http": "http://127.0.0.1:7892"},
    )
    assert module._read_system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7891"
    _registry(monkeypatch, {"http": "127.0.0.1:7892"})
    assert module._read_system_proxy("oauth2.googleapis.com") == "http://127.0.0.1:7892"


def test_windows_registry_bypass_is_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(monkeypatch, {"https": "https://127.0.0.1:7890"}, bypass=True)
    assert module.system_proxy("oauth2.googleapis.com") is None


@pytest.mark.parametrize("registry_proxy", ["https://127.0.0.1:7890", "127.0.0.1:7890"])
def test_windows_registry_secure_label_uses_plain_http_connect(
    monkeypatch: pytest.MonkeyPatch, registry_proxy: str
) -> None:
    _registry(monkeypatch, {"https": registry_proxy})
    actual_transport = httpx.AsyncHTTPTransport
    observed: list[tuple[str, bool]] = []

    def capture(*, proxy: str, trust_env: bool) -> httpx.AsyncHTTPTransport:
        observed.append((proxy, trust_env))
        return actual_transport(proxy=proxy, trust_env=trust_env)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", capture)
    transport = module.google_transport("https://oauth2.googleapis.com/token")
    assert isinstance(transport, actual_transport)
    assert observed == [("http://127.0.0.1:7890", False)]


def test_explicit_https_proxy_keeps_its_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(monkeypatch, {"https": "https://127.0.0.1:7890"})
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "https://127.0.0.1:7891")
    actual_transport = httpx.AsyncHTTPTransport
    observed: list[str] = []

    def capture(*, proxy: str, trust_env: bool) -> httpx.AsyncHTTPTransport:
        assert not trust_env
        observed.append(proxy)
        return actual_transport(proxy=proxy, trust_env=trust_env)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", capture)
    transport = module.google_transport("https://oauth2.googleapis.com/token")
    assert isinstance(transport, actual_transport)
    assert observed == ["https://127.0.0.1:7891"]


def test_windows_auto_pac_without_static_proxy_needs_explicit_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(monkeypatch, {})
    assert module.system_proxy("oauth2.googleapis.com") is None
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "http://127.0.0.1:7890")
    proxied = module.google_transport("https://oauth2.googleapis.com/token")
    assert isinstance(proxied, httpx.AsyncHTTPTransport)
    # No traffic was sent: merely constructing a transport has no network side effect.


def test_windows_proxy_is_google_only_and_direct_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(monkeypatch, {"https": "http://127.0.0.1:7890"})
    assert module.google_transport("http://127.0.0.1:1234") is None
    assert module.google_transport("https://example.org/") is None
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "direct")
    assert module.google_transport("https://oauth2.googleapis.com/token") is None


def test_windows_registry_errors_fail_to_direct_not_to_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(monkeypatch, {"https": "socks5://127.0.0.1:7890"})
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted-env:9999")
    assert module.google_transport("https://oauth2.googleapis.com/token") is None
    monkeypatch.setattr(
        urllib.request,
        "getproxies_registry",
        lambda: (_ for _ in ()).throw(OSError("missing registry")),
        raising=False,
    )
    module._cache.clear()
    assert module.google_transport("https://oauth2.googleapis.com/token") is None
