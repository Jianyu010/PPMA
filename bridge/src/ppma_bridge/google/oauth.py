"""Google desktop OAuth with PKCE and a state-bound loopback callback, inside Bridge only."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ppma_bridge.google.auth import TOKEN_URL, AuthorizationError, GoogleCredentials
from ppma_bridge.google.transport import UNREACHABLE_STATUSES, google_transport
from ppma_bridge.vault import Vault

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"

UNREACHABLE = (
    "PPMA could not reach Google (oauth2.googleapis.com) to finish the sign-in. Try again in a"
    " minute; if it keeps failing and your network needs a proxy, turn on the system proxy"
    " (System Settings → Network → Proxies) or set PPMA_GOOGLE_PROXY."
)
"""The browser may reach Google through a proxy the bridge does not use (#709); the code
exchange then fails on the network, which is not a credentials problem. A 502/503/504 may also be
Google's own, so the text asks for a retry first. At most 300 characters."""
UNUSABLE = "Google authorization returned unusable credentials."

DECLINED = "Google authorization was declined."
TIMED_OUT = (
    'Google never sent you back to PPMA. If Google said "Error 403: access_denied", add the'
    " address you signed in with as a test user (Google Auth Platform → Audience) and enable"
    " the connector's API in the same Cloud project, then try again."
)
"""Google shows a refused account its own error page and never calls back (#658), so a sign-in
that only times out was most likely refused there. At most 300 characters (the GUI's limit)."""


def parse_client(raw: Any) -> tuple[str, str]:
    """The id and secret of a Google *Desktop* OAuth client, as Google's JSON download holds it."""
    try:
        client = raw["installed"]
        client_id, client_secret = client["client_id"], client["client_secret"]
        if not isinstance(client_id, str) or not isinstance(client_secret, str):
            raise ValueError("invalid OAuth client")
        if not client_id or not client_secret:
            raise ValueError("empty OAuth client")
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthorizationError("Provide a Google Desktop OAuth client JSON file.") from exc
    return client_id, client_secret


async def authorize(
    client_file: Path | Mapping[str, Any],
    vault: Vault,
    account: str,
    scope: str,
    *,
    test_account: bool,
    browser: Callable[[str], Any] = webbrowser.open,
    timeout: float = 180,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Only a human-declared test account can be connected before flow policy exists."""
    if not test_account:
        raise AuthorizationError("Only explicitly declared test accounts can be connected.")
    if isinstance(client_file, Path):
        try:
            raw: Any = json.loads(client_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AuthorizationError("Provide a Google Desktop OAuth client JSON file.") from exc
    else:
        raw = client_file
    client_id, client_secret = parse_client(raw)
    exchange_transport = transport if transport is not None else google_transport(TOKEN_URL)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    done = threading.Event()
    result: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, format: str, *args: Any) -> None:
            pass  # An authorization code must never be logged, even on an invalid callback.

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            supplied = query.get("state", [])
            valid = (
                parts.path == "/callback"
                and len(supplied) == 1
                and hmac.compare_digest(supplied[0].encode(), state.encode())
            )
            if valid and (len(query.get("code", [])) == 1 or "error" in query):
                result.update(code="" if "error" in query else query.get("code", [""])[0])
                done.set()
                status = 200
            else:
                status = 400
            body = b"Return to PPMA. You can close this browser tab."
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Callback)
    redirect = f"http://127.0.0.1:{server.server_port}/callback"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        uri = (
            AUTH_URL
            + "?"
            + urlencode(
                {
                    "client_id": client_id,
                    "redirect_uri": redirect,
                    "response_type": "code",
                    "scope": scope,
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "access_type": "offline",
                    "prompt": "consent",
                    "include_granted_scopes": "false",
                }
            )
        )
        if browser(uri) is False:
            raise AuthorizationError("Open the Google authorization URL in a system browser.")
        if not await asyncio.to_thread(done.wait, timeout) or not result.get("code"):
            raise AuthorizationError(DECLINED if done.is_set() else TIMED_OUT)
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=20,
                transport=exchange_transport,
            ) as http:
                response = await http.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "authorization_code",
                        "code": result["code"],
                        "code_verifier": verifier,
                        "redirect_uri": redirect,
                        "client_id": client_id,
                        "client_secret": client_secret,
                    },
                )
            if response.status_code in UNREACHABLE_STATUSES:
                logger.warning(
                    "Google token exchange got HTTP %s from the network.", response.status_code
                )
                raise AuthorizationError(UNREACHABLE)
            if response.status_code != 200:
                raise AuthorizationError("Google did not authorize the requested connector.")
            tokens = response.json()
            granted = tokens.get("scope", scope)
            if not isinstance(granted, str):
                raise ValueError("invalid scopes")
            credential = GoogleCredentials.model_validate(
                {
                    "access_token": tokens["access_token"],
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "expires_at": time.time() + float(tokens["expires_in"]),
                    "scopes": granted.split(),
                    "test_account": True,
                }
            )
            credential.require_scope(scope)
            vault.put(account, credential.stored())
        except httpx.TransportError as exc:
            logger.warning("Google token exchange failed on the network (%s).", type(exc).__name__)
            raise AuthorizationError(UNREACHABLE) from exc
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            logger.warning("Google token answer was unusable (%s).", type(exc).__name__)
            raise AuthorizationError(UNUSABLE) from exc
    finally:
        # A cancelled sign-in (#658) must not leave the waiting thread to its timeout.
        done.set()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        worker.join(timeout=2)
        if exchange_transport is not None:
            await exchange_transport.aclose()
