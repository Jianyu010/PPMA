"""Microsoft sign-in: the device-code flow, and tokens that refresh from the OS keyring."""

from datetime import UTC, datetime
from urllib.parse import parse_qsl

import httpx
import pytest

from ppma_outlook import auth

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


class FakeMicrosoft:
    """The identity endpoints the connector talks to, with one pending poll by default."""

    def __init__(self, *, pending: int = 1) -> None:
        self.device_requests: list[dict[str, str]] = []
        self.token_requests: list[dict[str, str]] = []
        self.pending = pending
        self.error = ""
        """When set, every device-grant poll answers with this OAuth error."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = dict(parse_qsl(request.content.decode())) if request.content else {}
        if request.url.path.endswith("/devicecode"):
            self.device_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "device_code": "DEV",
                    "user_code": "AB12",
                    "verification_uri": "https://microsoft.com/devicelogin",
                    "interval": 0,
                    "expires_in": 900,
                    "message": "Go to https://microsoft.com/devicelogin and enter AB12",
                },
            )
        if request.url.path.endswith("/token"):
            self.token_requests.append(body)
            if body.get("grant_type") == DEVICE_GRANT:
                if self.error:
                    return httpx.Response(400, json={"error": self.error})
                if self.pending > 0:
                    self.pending -= 1
                    return httpx.Response(400, json={"error": "authorization_pending"})
                return httpx.Response(
                    200, json={"access_token": "ACC", "refresh_token": "REF", "expires_in": 3600}
                )
            if body.get("grant_type") == "refresh_token":
                if body.get("refresh_token") not in {"REF", "REF2"}:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(
                    200, json={"access_token": "ACC2", "refresh_token": "REF2", "expires_in": 3600}
                )
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """A fake keyring: one slot, seen by the module's storage functions."""
    store: dict[str, str | None] = {"token": None}
    monkeypatch.setattr(auth, "get_refresh_token", lambda: store["token"])
    monkeypatch.setattr(auth, "save_refresh_token", lambda token: store.__setitem__("token", token))
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "client-1")
    monkeypatch.delenv(auth.ENV, raising=False)
    return store


@pytest.mark.anyio
async def test_login_runs_the_device_flow_and_saves_the_refresh_token(
    saved: dict[str, str | None],
) -> None:
    microsoft = FakeMicrosoft()
    told: list[str] = []
    tokens = await auth.device_login(told.append, transport=microsoft.transport())
    assert told == ["Go to https://microsoft.com/devicelogin and enter AB12"]
    assert microsoft.device_requests == [{"client_id": "client-1", "scope": auth.SCOPES}]
    assert microsoft.token_requests[0]["grant_type"] == DEVICE_GRANT
    assert (tokens.access, tokens.refresh) == ("ACC", "REF")
    assert saved["token"] == "REF"


@pytest.mark.anyio
async def test_login_without_a_configured_app_refuses_to_start(
    saved: dict[str, str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(auth.CLIENT_ID_ENV, raising=False)
    with pytest.raises(auth.AuthError, match="PPMA_OUTLOOK_CLIENT_ID"):
        await auth.device_login(lambda _: None, transport=FakeMicrosoft().transport())


@pytest.mark.anyio
async def test_a_declined_login_is_an_error_not_a_loop(saved: dict[str, str | None]) -> None:
    microsoft = FakeMicrosoft(pending=99)
    microsoft.error = "authorization_declined"
    with pytest.raises(auth.AuthError, match="declined"):
        await auth.device_login(lambda _: None, transport=microsoft.transport())
    microsoft.error = "expired_token"
    with pytest.raises(auth.AuthError, match="expired"):
        await auth.device_login(lambda _: None, transport=microsoft.transport())


@pytest.mark.anyio
async def test_a_fresh_token_source_serves_the_environment_override(
    saved: dict[str, str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(auth.ENV, "OVERRIDE")
    microsoft = FakeMicrosoft()
    source = auth.TokenSource(transport=microsoft.transport())
    assert await source.token() == "OVERRIDE"
    assert microsoft.token_requests == []


@pytest.mark.anyio
async def test_the_token_source_refreshes_once_and_follows_rotation(
    saved: dict[str, str | None],
) -> None:
    saved["token"] = "REF"
    microsoft = FakeMicrosoft()
    source = auth.TokenSource(
        transport=microsoft.transport(),
        clock=lambda: datetime(2026, 10, 20, 9, 0, tzinfo=UTC),
    )
    assert await source.token() == "ACC2"
    assert await source.token() == "ACC2"  # cached: one refresh, not one per call
    assert microsoft.token_requests == [
        {
            "client_id": "client-1",
            "grant_type": "refresh_token",
            "refresh_token": "REF",
            "scope": auth.SCOPES,
        }
    ]
    assert saved["token"] == "REF2"  # the rotated token replaces the used one


@pytest.mark.anyio
async def test_an_expired_refresh_token_says_to_sign_in_again(
    saved: dict[str, str | None],
) -> None:
    saved["token"] = "STALE"
    source = auth.TokenSource(transport=FakeMicrosoft().transport())
    with pytest.raises(auth.AuthError, match="--login"):
        await source.token()


@pytest.mark.anyio
async def test_without_any_saved_sign_in_the_token_source_refuses(
    saved: dict[str, str | None],
) -> None:
    source = auth.TokenSource(transport=FakeMicrosoft().transport())
    with pytest.raises(auth.AuthError, match="--login"):
        await source.token()
