"""Google-only proxy routing; local north traffic never uses these settings.

``PPMA_GOOGLE_PROXY`` names the proxy for Google's official hosts. Unset, the OS system proxy is
used for them (macOS system settings or Windows WinINET static proxy), so a network that
reaches Google only through a system proxy works without extra environment configuration.
PAC/automatic proxy scripts are not resolved: set ``PPMA_GOOGLE_PROXY`` explicitly for those.
``PPMA_GOOGLE_PROXY=direct`` turns the fallback off (#709).
"""

import logging
import os
import sys
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

GOOGLE_HOSTS = frozenset(
    {
        "accounts.google.com",
        "oauth2.googleapis.com",
        "www.googleapis.com",
        "gmail.googleapis.com",
    }
)

DIRECT = "direct"
"""``PPMA_GOOGLE_PROXY`` value that connects to Google directly, ignoring the system proxy."""


UNREACHABLE_STATUSES = frozenset({407, 502, 503, 504})
"""Statuses a proxy answers with itself (its own auth, or Google out of its reach), or Google
when it is briefly unavailable: never an authorization problem, so the user is told to retry and
then check the network, not to sign in again."""

CACHE_SECONDS = 60.0
"""How long one system proxy lookup is reused, so the OS is not read on every Google call."""

_cache: dict[str, tuple[float, str | None]] = {}


class ProxyConfigError(Exception):
    """An actionable proxy setting error, never an authorization or provider failure."""


def system_proxy(host: str) -> str | None:
    """The OS system proxy for HTTPS to ``host`` (macOS/Windows), or ``None``.

    Consult OS settings directly, not environment variables: Google's credential-bearing
    requests must not inherit arbitrary HTTPS_PROXY. On Windows only a static WinINET user
    proxy is supported (not PAC/auto-detect). Respect OS bypass settings and cache the result.
    """
    now = time.monotonic()
    cached = _cache.get(host)
    if cached is not None and cached[0] > now:
        return cached[1]
    found = _read_system_proxy(host)
    _cache[host] = (now + CACHE_SECONDS, found)
    return found


def _read_system_proxy(host: str) -> str | None:
    if sys.platform not in {"darwin", "win32"}:
        return None
    import urllib.request

    try:
        if sys.platform == "darwin":
            # These OS-specific urllib functions are not in cross-platform typeshed.
            bypass = getattr(urllib.request, "proxy_bypass_macosx_sysconf")  # noqa: B009
            macos_proxies = getattr(urllib.request, "getproxies_macosx_sysconf")  # noqa: B009
            found: dict[str, str] = macos_proxies()
        else:
            # Unlike urllib.getproxies(), these do not read process proxy env vars.
            # WinINET covers the current user's static system proxy, not PAC scripts.
            bypass = getattr(urllib.request, "proxy_bypass_registry")  # noqa: B009
            found = getattr(urllib.request, "getproxies_registry")()  # noqa: B009
        if bypass(host):
            return None
    except (AttributeError, OSError, ValueError, TypeError):
        return None
    proxy = found.get("https") or found.get("http")
    if sys.platform == "win32" and proxy:
        # WinINET's "https" entry marks the HTTPS *destination*, not TLS
        # to the proxy. A single proxy may be "https://host:port"; per-protocol
        # settings may instead return bare "host:port". Both are HTTP CONNECT.
        if proxy.lower().startswith("https://"):
            return "http://" + proxy[len("https://") :]
        if "://" not in proxy:
            return "http://" + proxy
    return proxy


def _valid(proxy: str) -> bool:
    try:
        parsed = urlsplit(proxy)
        port = parsed.port
    except ValueError:
        return False
    return (
        port != 0
        and parsed.scheme in {"http", "https"}
        and bool(parsed.hostname)
        and not parsed.query
        and not parsed.fragment
        and parsed.path in {"", "/"}
    )


def google_transport(
    url: str, *, system: Callable[[str], str | None] | None = None
) -> httpx.AsyncBaseTransport | None:
    """A proxied transport for official Google HTTPS endpoints, with TLS verification.

    ``None`` means connect directly: a non-Google URL, ``PPMA_GOOGLE_PROXY=direct``, or no
    explicit or system proxy.
    """
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in GOOGLE_HOSTS:
        return None
    proxy = os.environ.get("PPMA_GOOGLE_PROXY", "").strip()
    if proxy.casefold() == DIRECT:
        return None
    if proxy:
        if not _valid(proxy):
            raise ProxyConfigError("PPMA_GOOGLE_PROXY must be an HTTP(S) proxy URL or 'direct'.")
        try:
            return httpx.AsyncHTTPTransport(proxy=proxy, trust_env=False)
        except (ValueError, httpx.InvalidURL):
            raise ProxyConfigError(
                "PPMA_GOOGLE_PROXY must be an HTTP(S) proxy URL or 'direct'."
            ) from None
    found = (system or system_proxy)(target.hostname)
    if not found:
        return None
    if not _valid(found):
        # A SOCKS or malformed system proxy: connect directly rather than fail every call.
        logger.warning("Ignoring a system proxy that is not an HTTP(S) proxy URL for Google.")
        return None
    try:
        return httpx.AsyncHTTPTransport(proxy=found, trust_env=False)
    except (ValueError, httpx.InvalidURL):
        logger.warning("Ignoring a system proxy httpx cannot use for Google.")
        return None
