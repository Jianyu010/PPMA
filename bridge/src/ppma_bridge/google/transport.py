"""Google-only proxy routing; local north traffic never uses these settings.

``PPMA_GOOGLE_PROXY`` names the proxy for Google's official hosts. Unset, the OS system proxy is
used for them (macOS: System Settings → Network → Proxies), so a network that reaches Google only
through it works without setup: PPMA.app started from the Dock gets no proxy in its environment
(#709, as #581 for the CLI agents). ``PPMA_GOOGLE_PROXY=direct`` turns the fallback off.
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
    """The OS system proxy for HTTPS to ``host`` (macOS only), or ``None``.

    Read as ``urllib`` reads it; a host the system settings bypass gets none. Elsewhere a proxy
    lives only in the environment, which the bridge does not trust for Google traffic. The
    lookup is a blocking OS read, so each host's answer is reused for ``CACHE_SECONDS``.
    """
    now = time.monotonic()
    cached = _cache.get(host)
    if cached is not None and cached[0] > now:
        return cached[1]
    found = _read_system_proxy(host)
    _cache[host] = (now + CACHE_SECONDS, found)
    return found


def _read_system_proxy(host: str) -> str | None:
    if sys.platform != "darwin":
        return None
    import urllib.request

    try:
        # Defined only on macOS, so typeshed leaves them out.
        bypass = getattr(urllib.request, "proxy_bypass_macosx_sysconf")  # noqa: B009
        if bypass(host):
            return None
        found: dict[str, str] = getattr(urllib.request, "getproxies_macosx_sysconf")()  # noqa: B009
    except (AttributeError, OSError, ValueError, TypeError):
        return None
    return found.get("https") or found.get("http")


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
