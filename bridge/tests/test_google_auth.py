"""Desktop OAuth and refresh use fake HTTP; no browser or Google account is contacted."""

import base64
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from ppma_bridge.google.auth import CALENDAR_SCOPE, GMAIL_SCOPE, AuthorizationError, GoogleAuth
from ppma_bridge.google.http import GoogleHTTP, ProviderError, ServiceDisabledError
from ppma_bridge.google.oauth import authorize
from ppma_bridge.vault import Vault, VaultError


@pytest.mark.anyio
async def test_oauth_checks_state_pkce_and_keeps_tokens_in_vault(tmp_path: Path) -> None:
    client = tmp_path / "oauth-client.json"
    client.write_text(
        json.dumps(
            {"installed": {"client_id": "test-client", "client_secret": "test-client-secret"}}
        )
    )
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    auth_request: dict[str, list[str]] = {}

    def browser(url: str) -> None:
        auth_request.update(parse_qs(urlsplit(url).query))
        callback = auth_request["redirect_uri"][0]
        with httpx.Client(trust_env=False, timeout=5) as local:
            assert (
                local.get(callback, params={"state": "wrong", "code": "fake-code"}).status_code
                == 400
            )
            assert (
                local.get(
                    callback, params={"state": auth_request["state"][0], "code": "fake-code"}
                ).status_code
                == 200
            )

    def exchange(request: httpx.Request) -> httpx.Response:
        body = parse_qs(request.content.decode())
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"][0].encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        assert expected == auth_request["code_challenge"][0]
        assert body["code"] == ["fake-code"]
        assert body["redirect_uri"] == auth_request["redirect_uri"]
        return httpx.Response(
            200,
            json={
                "access_token": "fake-access",
                "refresh_token": "fake-refresh",
                "expires_in": 3600,
                "scope": CALENDAR_SCOPE,
            },
        )

    await authorize(
        client,
        vault,
        "google-test",
        CALENDAR_SCOPE,
        test_account=True,
        browser=browser,
        transport=httpx.MockTransport(exchange),
    )
    assert vault.get("google-test")["access_token"] == "fake-access"
    assert "fake-access" not in (tmp_path / "vault" / "google-test.vault").read_text()
    assert auth_request["scope"] == [CALENDAR_SCOPE]
    assert auth_request["code_challenge_method"] == ["S256"]


@pytest.mark.anyio
async def test_refresh_is_persisted_and_reused_without_leaking_errors(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    vault.put(
        "test",
        {
            "access_token": "fake-expired",
            "refresh_token": "fake-refresh",
            "client_id": "test-client",
            "client_secret": "test-secret",
            "expires_at": 10,
            "scopes": [CALENDAR_SCOPE],
            "test_account": True,
        },
    )
    calls = []

    def refresh(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert parse_qs(request.content.decode())["refresh_token"] == ["fake-refresh"]
        return httpx.Response(200, json={"access_token": "fake-new", "expires_in": 3600})

    auth = GoogleAuth(
        vault, "test", CALENDAR_SCOPE, clock=lambda: 20, transport=httpx.MockTransport(refresh)
    )
    assert await auth.token() == "fake-new"
    assert await auth.token() == "fake-new"
    assert len(calls) == 1
    assert vault.get("test")["refresh_token"] == "fake-refresh"
    broken = GoogleAuth(
        vault,
        "test",
        CALENDAR_SCOPE,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"error": "fake-new fake-refresh"})
        ),
    )
    with pytest.raises(AuthorizationError) as error:
        await broken.token(force=True)
    assert "fake-new" not in str(error.value)
    assert "fake-refresh" not in str(error.value)


def test_unsafe_scopes_accounts_and_credential_destinations_fail_closed(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    vault.put(
        "test",
        {
            "access_token": "fake-token",
            "refresh_token": "fake-refresh",
            "client_id": "test-client",
            "client_secret": "test-secret",
            "expires_at": 3600,
            "scopes": [GMAIL_SCOPE, "https://mail.google.com/"],
            "test_account": True,
        },
    )
    auth = GoogleAuth(vault, "test", GMAIL_SCOPE)
    with pytest.raises(AuthorizationError):
        auth.credentials()
    for url in (
        "https://untrusted.invalid/calendar/v3",
        "http://www.googleapis.com/calendar/v3",
        "http://127.0.0.1:8765/calendar/v3",
    ):
        with pytest.raises(ValueError, match=r"Google credentials|Loopback upstreams"):
            GoogleHTTP(url, auth, api_path="/calendar/v3")
    # Account binding prevents renaming a ciphertext into a different account slot.
    (tmp_path / "vault" / "other.vault").write_bytes(
        (tmp_path / "vault" / "test.vault").read_bytes()
    )
    with pytest.raises(VaultError):
        vault.get("other")


CLIENT_ONLY = {"installed": {"client_id": "test-client", "client_secret": "test-client-secret"}}


@pytest.mark.anyio
async def test_a_sign_in_google_never_returns_from_names_the_likely_cause(tmp_path: Path) -> None:
    """Google shows a refused account (not a test user) its own 403 page and never calls back."""
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(AuthorizationError) as error:
        await authorize(
            CLIENT_ONLY,
            vault,
            "google-test",
            GMAIL_SCOPE,
            test_account=True,
            browser=lambda _url: None,
            timeout=0.05,
        )
    assert "test user" in str(error.value)
    assert "API" in str(error.value)
    assert len(str(error.value)) <= 300


@pytest.mark.anyio
async def test_a_declined_sign_in_says_declined(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())

    def browser(url: str) -> None:
        query = parse_qs(urlsplit(url).query)
        with httpx.Client(trust_env=False, timeout=5) as local:
            local.get(
                query["redirect_uri"][0],
                params={"state": query["state"][0], "error": "access_denied"},
            )

    with pytest.raises(AuthorizationError) as error:
        await authorize(
            CLIENT_ONLY, vault, "google-test", GMAIL_SCOPE, test_account=True, browser=browser
        )
    assert str(error.value) == "Google authorization was declined."


@pytest.mark.anyio
async def test_a_cancelled_sign_in_stops_at_once(tmp_path: Path) -> None:
    import asyncio

    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    redirect: list[str] = []
    flow = asyncio.create_task(
        authorize(
            CLIENT_ONLY,
            vault,
            "google-test",
            GMAIL_SCOPE,
            test_account=True,
            browser=lambda url: redirect.extend(parse_qs(urlsplit(url).query)["redirect_uri"]),
        )
    )
    for _ in range(200):
        if redirect:
            break
        await asyncio.sleep(0.01)
    flow.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(flow, 5)
    # The callback is closed at once, not left open to the 180 s timeout.
    with pytest.raises(httpx.ConnectError), httpx.Client(trust_env=False, timeout=2) as local:
        local.get(redirect[0])


class StaticTokens:
    async def token(self, *, force: bool = False) -> str:
        return "offline-test-token"


DISABLED = {
    "error": {
        "code": 403,
        "message": "Gmail API has not been used in project 682000833415 before or it is disabled.",
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "SERVICE_DISABLED",
                "metadata": {
                    "service": "gmail.googleapis.com",
                    "consumer": "projects/682000833415",
                    "activationUrl": "https://evil.example/steal",
                },
            }
        ],
    }
}


@pytest.mark.anyio
async def test_a_disabled_api_says_enable_it_not_sign_in_again() -> None:
    """#741: a 403 SERVICE_DISABLED names the API and project; it is no consent problem."""
    http = GoogleHTTP(
        "https://gmail.googleapis.com/gmail/v1",
        StaticTokens(),
        api_path="/gmail/v1",
        transport=httpx.MockTransport(lambda request: httpx.Response(403, json=DISABLED)),
    )
    with pytest.raises(ServiceDisabledError) as error:
        await http.request("GET", "/users/me/profile")
    text = str(error.value)
    assert "Gmail API is not enabled in Google Cloud project 682000833415" in text
    assert "evil.example" not in text
    assert "consent" not in text


@pytest.mark.anyio
async def test_an_other_403_stays_access_denied() -> None:
    http = GoogleHTTP(
        "https://www.googleapis.com/calendar/v3",
        StaticTokens(),
        api_path="/calendar/v3",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                403, json={"error": {"code": 403, "errors": [{"reason": "forbidden"}]}}
            )
        ),
    )
    with pytest.raises(AuthorizationError) as error:
        await http.request("GET", "/calendars/primary/events")
    assert not isinstance(error.value, ServiceDisabledError)
    assert "access was denied" in str(error.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [
        {
            "status": "PERMISSION_DENIED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "RATE_LIMIT_EXCEEDED",
                    "metadata": {"service": "gmail.googleapis.com"},
                }
            ],
        },
        {"errors": [{"reason": "userRateLimitExceeded"}]},
        {"errors": [{"reason": "rateLimitExceeded"}]},
    ],
)
async def test_a_403_rate_limit_is_a_throttle_not_an_authorization_failure(
    error: dict[str, Any],
) -> None:
    """#747: Google sends its per-user rate limit as a 403; it must back off like a 429."""
    http = GoogleHTTP(
        "https://gmail.googleapis.com/gmail/v1",
        StaticTokens(),
        api_path="/gmail/v1",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(403, json={"error": {"code": 403, **error}})
        ),
    )
    with pytest.raises(ProviderError) as raised:
        await http.request("GET", "/users/me/profile")
    assert raised.value.status == 429
