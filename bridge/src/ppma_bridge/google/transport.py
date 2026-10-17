"""Explicit Google-only proxy routing; local north traffic never uses this setting."""

import os
from urllib.parse import urlsplit

import httpx


class ProxyConfigError(Exception):
    """An actionable proxy setting error, never an authorization or provider failure."""


def google_transport(url: str) -> httpx.AsyncBaseTransport | None:
    """Use PPMA_GOOGLE_PROXY only for official HTTPS endpoints, with TLS verification."""
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in {
        "accounts.google.com",
        "oauth2.googleapis.com",
        "www.googleapis.com",
        "gmail.googleapis.com",
    }:
        return None
    proxy = os.environ.get("PPMA_GOOGLE_PROXY", "")
    if not proxy:
        return None
    try:
        parsed = urlsplit(proxy)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("invalid proxy")
        if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
            raise ValueError("invalid proxy")
        return httpx.AsyncHTTPTransport(proxy=proxy, trust_env=False)
    except (ValueError, httpx.InvalidURL):
        raise ProxyConfigError("PPMA_GOOGLE_PROXY must be an HTTP(S) proxy URL.") from None
