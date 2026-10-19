"""Connecting a connector's account from the GUI runs the same steps as ``ppma-bridge connect``."""

import asyncio
import functools
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from ppma_bridge.accounts import CLIENT, Accounts
from ppma_bridge.catalog import configured
from ppma_bridge.connector_specs import oauth_account
from ppma_bridge.google.auth import CALENDAR_SCOPE, AuthorizationError
from ppma_bridge.google.oauth import authorize
from ppma_bridge.host import create_host
from ppma_bridge.models import AccountRequest
from ppma_bridge.service import BridgeService
from ppma_bridge.vault import Vault

KEY = "account-bridge-management-credential-" * 2
HEADERS = {"Authorization": f"Bearer {KEY}"}
CLIENT_JSON = {
    "installed": {
        "client_id": "test-client",
        "client_secret": "test-client-secret",
        "project_id": "dropped",
        "redirect_uris": ["http://localhost"],
    }
}


class FakeOAuth:
    """Stands in for Google: records the call and waits until the test lets the owner finish."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.finish = asyncio.Event()
        self.fail: str | None = None

    async def __call__(
        self,
        client_file: Path | Mapping[str, Any],
        vault: Vault,
        account: str,
        scope: str,
        *,
        test_account: bool,
        browser: Callable[[str], Any],
    ) -> None:
        self.calls.append(
            {"client": client_file, "account": account, "scope": scope, "test": test_account}
        )
        browser("https://accounts.google.com/o/oauth2/v2/auth?state=fake")
        await self.finish.wait()
        if self.fail is not None:
            raise AuthorizationError(self.fail)
        vault.put(account, {"access_token": "fake-access", "refresh_token": "fake-refresh"})


def accounts(tmp_path: Path, oauth: FakeOAuth, opened: list[str]) -> tuple[Accounts, Vault]:
    vault = Vault(tmp_path / "bridge" / "vault", master_key=Fernet.generate_key())
    return (
        Accounts(tmp_path / "bridge", vault=lambda: vault, browser=opened.append, authorize=oauth),
        vault,
    )


async def until(predicate: Callable[[], bool]) -> None:
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


@pytest.mark.anyio
async def test_a_gui_connect_stores_tokens_and_the_client_and_writes_the_spec(
    tmp_path: Path,
) -> None:
    oauth, opened = FakeOAuth(), list[str]()
    signin, vault = accounts(tmp_path, oauth, opened)
    host = create_host(
        BridgeService(tmp_path / "links.json", tmp_path / "native"), KEY, accounts=signin
    )
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        before = await client.get("/connectors/gcal/account", headers=HEADERS)
        assert before.json() == {
            "app": "gcal",
            "state": "none",
            "account": None,
            "has_client": False,
            "url": None,
            "detail": None,
        }
        body = {"account": "personal", "test_account": True, "client": CLIENT_JSON}
        assert (await client.post("/connectors/gcal/account", json=body)).status_code == 401
        started = await client.post("/connectors/gcal/account", headers=HEADERS, json=body)
        assert started.status_code == 202
        assert started.headers["cache-control"] == "no-store"
        assert started.json()["state"] == "waiting"
        assert started.json()["url"].startswith("https://accounts.google.com/")
        assert opened == [started.json()["url"]]
        again = await client.post("/connectors/gcal/account", headers=HEADERS, json=body)
        assert again.status_code == 409

        oauth.finish.set()
        await until(lambda: signin.status("gcal").state == "connected")
        done = (await client.get("/connectors/gcal/account", headers=HEADERS)).json()
        assert done["state"] == "connected"
        assert done["account"] == "personal"
        assert done["has_client"] is True
        assert "test-client-secret" not in json.dumps(done)

    [call] = oauth.calls
    assert call == {
        "client": {
            "installed": {"client_id": "test-client", "client_secret": "test-client-secret"}
        },
        "account": oauth_account("personal", "gcal"),
        "scope": CALENDAR_SCOPE,
        "test": True,
    }
    assert vault.get(oauth_account("personal", "gcal"))["access_token"] == "fake-access"
    # Only what a sign-in needs is kept of Google's download.
    assert vault.get(CLIENT) == {
        "installed": {"client_id": "test-client", "client_secret": "test-client-secret"}
    }
    spec = configured(tmp_path / "bridge")["gcal"]
    assert (spec.account, spec.test_account) == ("personal", True)


@pytest.mark.anyio
async def test_the_kept_client_is_reused_and_a_failure_is_readable(tmp_path: Path) -> None:
    oauth, opened = FakeOAuth(), list[str]()
    signin, vault = accounts(tmp_path, oauth, opened)
    vault.put(CLIENT, {"installed": {"client_id": "kept", "client_secret": "kept-secret"}})
    oauth.fail = "Google authorization was declined."
    oauth.finish.set()
    await signin.connect("gmail", AccountRequest(account="work", test_account=True))
    await until(lambda: signin.status("gmail").state != "waiting")
    status = signin.status("gmail")
    assert status.state == "failed"
    assert status.detail == "Google authorization was declined."
    assert oauth.calls[0]["client"] == vault.get(CLIENT)
    assert "gmail" not in configured(tmp_path / "bridge")


@pytest.mark.anyio
async def test_a_chosen_client_is_kept_even_when_the_sign_in_fails(tmp_path: Path) -> None:
    oauth, opened = FakeOAuth(), list[str]()
    signin, vault = accounts(tmp_path, oauth, opened)
    oauth.fail = "x" * 1000
    oauth.finish.set()
    request = AccountRequest(account="personal", test_account=True, client=CLIENT_JSON)
    await signin.connect("gcal", request)
    await until(lambda: signin.status("gcal").state != "waiting")
    status = signin.status("gcal")
    assert status.state == "failed"
    # Bounded at the source, so PPMA's proxy accepts it.
    assert status.detail == "x" * 300
    assert status.has_client
    assert vault.get(CLIENT) == {
        "installed": {"client_id": "test-client", "client_secret": "test-client-secret"}
    }


@pytest.mark.anyio
async def test_connect_refuses_what_it_cannot_start(tmp_path: Path) -> None:
    oauth, opened = FakeOAuth(), list[str]()
    signin, _ = accounts(tmp_path, oauth, opened)
    host = create_host(
        BridgeService(tmp_path / "links.json", tmp_path / "native"), KEY, accounts=signin
    )
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        post = client.post
        no_client = await post(
            "/connectors/gcal/account",
            headers=HEADERS,
            json={"account": "personal", "test_account": True},
        )
        assert no_client.status_code == 422
        assert no_client.json()["detail"] == "Choose your Google Desktop OAuth client file."
        web_client = await post(
            "/connectors/gcal/account",
            headers=HEADERS,
            json={"account": "personal", "test_account": True, "client": {"web": {}}},
        )
        assert web_client.status_code == 422
        not_test = await post(
            "/connectors/gcal/account",
            headers=HEADERS,
            json={"account": "personal", "test_account": False, "client": CLIENT_JSON},
        )
        assert not_test.status_code == 422
        bad_name = await post(
            "/connectors/gcal/account",
            headers=HEADERS,
            json={"account": "Not Valid", "test_account": True, "client": CLIENT_JSON},
        )
        assert bad_name.status_code == 422
        unknown = await post(
            "/connectors/nope/account",
            headers=HEADERS,
            json={"account": "personal", "test_account": True, "client": CLIENT_JSON},
        )
        assert unknown.status_code == 404
        assert (await client.get("/connectors/nope/account", headers=HEADERS)).status_code == 404
    assert oauth.calls == []


@pytest.mark.anyio
async def test_a_host_without_accounts_has_no_account_routes(tmp_path: Path) -> None:
    host = create_host(BridgeService(tmp_path / "links.json", tmp_path / "native"), KEY)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        assert (await client.get("/connectors/gcal/account", headers=HEADERS)).status_code == 404


@pytest.mark.anyio
async def test_the_real_flow_runs_against_a_fake_google(tmp_path: Path) -> None:
    """``authorize`` itself, with the GUI's client and a faked Google token endpoint."""
    vault = Vault(tmp_path / "bridge" / "vault", master_key=Fernet.generate_key())

    def owner_signs_in(url: str) -> None:
        query = parse_qs(urlsplit(url).query)
        assert query["client_id"] == ["test-client"]

        def callback() -> None:
            with httpx.Client(trust_env=False, timeout=5) as local:
                local.get(
                    query["redirect_uri"][0], params={"state": query["state"][0], "code": "c"}
                )

        # The browser returns at once; the owner signs in a moment later.
        asyncio.get_running_loop().run_in_executor(None, callback)

    def google(request: httpx.Request) -> httpx.Response:
        assert parse_qs(request.content.decode())["client_secret"] == ["test-client-secret"]
        return httpx.Response(
            200,
            json={
                "access_token": "fake-access",
                "refresh_token": "fake-refresh",
                "expires_in": 3600,
                "scope": CALENDAR_SCOPE,
            },
        )

    signin = Accounts(
        tmp_path / "bridge",
        vault=lambda: vault,
        browser=owner_signs_in,
        authorize=functools.partial(authorize, transport=httpx.MockTransport(google)),
    )
    request = AccountRequest(account="personal", test_account=True, client=CLIENT_JSON)
    await signin.connect("gcal", request)
    await until(lambda: signin.status("gcal").state != "waiting")
    assert signin.status("gcal").state == "connected"
    stored = vault.get(oauth_account("personal", "gcal"))
    assert (stored["refresh_token"], stored["test_account"]) == ("fake-refresh", True)


class FakeInstaller:
    """Records removals; the account routes never install."""

    def __init__(self) -> None:
        self.removed: list[str] = []

    def listing(self) -> list[Any]:
        return []

    def remove(self, app: str) -> None:
        self.removed.append(app)


@pytest.mark.anyio
async def test_a_connector_is_not_removed_while_its_sign_in_runs(tmp_path: Path) -> None:
    """The GUI may not know a sign-in still runs (its status reads failed); the bridge does."""
    from typing import cast

    from ppma_bridge.connector_install import Installer

    oauth, opened = FakeOAuth(), list[str]()
    signin, _ = accounts(tmp_path, oauth, opened)
    installer = FakeInstaller()
    host = create_host(
        BridgeService(tmp_path / "links.json", tmp_path / "native"),
        KEY,
        installer=cast(Installer, installer),
        accounts=signin,
    )
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        body = {"account": "personal", "test_account": True, "client": CLIENT_JSON}
        started = await client.post("/connectors/gcal/account", headers=HEADERS, json=body)
        assert started.status_code == 202
        refused = await client.delete("/connectors/gcal", headers=HEADERS)
        assert refused.status_code == 423
        assert installer.removed == []
        oauth.finish.set()
        await until(lambda: not signin.signing_in("gcal"))
        assert (await client.delete("/connectors/gcal", headers=HEADERS)).status_code == 204
    assert installer.removed == ["gcal"]


@pytest.mark.anyio
async def test_a_running_sign_in_can_be_cancelled_and_the_connector_removed(
    tmp_path: Path,
) -> None:
    """Google never calls back after refusing an account (#658): the owner cancels instead of
    waiting three minutes, and nothing failed is left to show."""
    from typing import cast

    from ppma_bridge.connector_install import Installer

    oauth, opened = FakeOAuth(), list[str]()
    signin, _ = accounts(tmp_path, oauth, opened)
    installer = FakeInstaller()
    host = create_host(
        BridgeService(tmp_path / "links.json", tmp_path / "native"),
        KEY,
        installer=cast(Installer, installer),
        accounts=signin,
    )
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        # Nothing running: cancelling says how things stand.
        idle = await client.delete("/connectors/gcal/account", headers=HEADERS)
        assert idle.status_code == 200
        assert idle.json()["state"] == "none"
        assert (await client.delete("/connectors/gcal/account")).status_code == 401

        body = {"account": "personal", "test_account": True, "client": CLIENT_JSON}
        started = await client.post("/connectors/gcal/account", headers=HEADERS, json=body)
        assert started.json()["state"] == "waiting"
        cancelled = await client.delete("/connectors/gcal/account", headers=HEADERS)
        assert cancelled.status_code == 200
        assert cancelled.headers["cache-control"] == "no-store"
        assert cancelled.json()["state"] == "none"
        assert cancelled.json()["detail"] is None
        assert not signin.signing_in("gcal")
        assert "gcal" not in configured(tmp_path / "bridge")
        assert (await client.delete("/connectors/gcal", headers=HEADERS)).status_code == 204
    assert installer.removed == ["gcal"]


@pytest.mark.anyio
async def test_cancelling_keeps_an_account_connected_before(tmp_path: Path) -> None:
    oauth, opened = FakeOAuth(), list[str]()
    signin, _ = accounts(tmp_path, oauth, opened)
    oauth.finish.set()
    request = AccountRequest(account="personal", test_account=True, client=CLIENT_JSON)
    await signin.connect("gmail", request)
    await until(lambda: signin.status("gmail").state == "connected")
    oauth.finish.clear()
    await signin.connect("gmail", AccountRequest(account="work", test_account=True))
    assert signin.status("gmail").state == "waiting"
    status = await signin.cancel("gmail")
    assert (status.state, status.account) == ("connected", "personal")
