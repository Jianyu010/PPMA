"""Connect a connector's account from the GUI, as ``ppma-bridge connect`` does (#543).

The owner chooses the Google Desktop OAuth client file in the GUI (kept in the vault for the next
connect), names the account and declares it a test account. The Bridge runs the OAuth flow, opening
the system browser, keeps the tokens in its vault and writes the connector's spec; the catalog then
starts the connector and it shows up among the apps to link. A flow waits up to three minutes for
the owner, so it runs as a job here and the GUI reads its status.
"""

import asyncio
import logging
import webbrowser
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ppma_bridge.catalog import configure, configured
from ppma_bridge.connector_registry import definitions
from ppma_bridge.connector_specs import ConnectorSpec, oauth_account
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.oauth import authorize, parse_client
from ppma_bridge.google.transport import ProxyConfigError
from ppma_bridge.local import BridgeError
from ppma_bridge.models import AccountRequest, AccountStatus
from ppma_bridge.vault import Vault, VaultError

logger = logging.getLogger(__name__)

CLIENT = "google-oauth-client"
"""The vault entry holding the owner's Desktop OAuth client, shared by every Google connector."""

DETAIL_LIMIT = 300
"""The longest failure text the GUI shows (PPMA's proxy refuses a longer one)."""


class Authorize(Protocol):
    """``ppma_bridge.google.oauth.authorize``; a seam for offline tests."""

    def __call__(
        self,
        client_file: Path | Mapping[str, Any],
        vault: Vault,
        account: str,
        scope: str,
        *,
        test_account: bool,
        browser: Callable[[str], Any],
    ) -> Awaitable[None]: ...


@dataclass
class _Job:
    account: str
    task: "asyncio.Task[None] | None" = None
    url: str | None = None
    detail: str | None = None


class Accounts:
    """One sign-in at a time per connector; the outcome of the last one stays readable."""

    def __init__(
        self,
        directory: Path,
        *,
        vault: Callable[[], Vault] | None = None,
        browser: Callable[[str], Any] = webbrowser.open,
        authorize: Authorize = authorize,
    ) -> None:
        self.directory = directory
        self._vault_factory = vault or (lambda: Vault(directory / "vault"))
        self._vault: Vault | None = None
        self.browser = browser
        self.authorize = authorize
        self.jobs: dict[str, _Job] = {}

    def vault(self) -> Vault:
        if self._vault is None:
            self._vault = self._vault_factory()
        return self._vault

    def status(self, app: str) -> AccountStatus:
        self._known(app)
        try:
            has_client = self.vault().exists(CLIENT)
        except VaultError:
            has_client = False
        job = self.jobs.get(app)
        if job is not None and job.task is not None and not job.task.done():
            return AccountStatus(
                app=app, state="waiting", account=job.account, has_client=has_client, url=job.url
            )
        spec = configured(self.directory).get(app)
        if job is not None and job.detail is not None:
            # The last sign-in failed; an account connected before it still works.
            return AccountStatus(
                app=app,
                state="failed",
                account=spec.account if spec is not None else job.account,
                has_client=has_client,
                detail=job.detail,
            )
        if spec is not None:
            return AccountStatus(
                app=app, state="connected", account=spec.account, has_client=has_client
            )
        return AccountStatus(app=app, state="none", has_client=has_client)

    def signing_in(self, app: str) -> bool:
        """Whether a sign-in to this connector is still running."""
        job = self.jobs.get(app)
        return job is not None and job.task is not None and not job.task.done()

    async def connect(self, app: str, request: AccountRequest) -> AccountStatus:
        """Check what can be checked now, then start the sign-in and say it is waiting."""
        self._known(app)
        current = self.jobs.get(app)
        if current is not None and current.task is not None and not current.task.done():
            raise BridgeError("Signing in to this connector is already under way.", 409)
        try:
            # The vault may ask the OS keychain for its key and reads files: off the event loop.
            vault = await asyncio.to_thread(self.vault)
            client = await asyncio.to_thread(_choose_client, vault, request)
        except AuthorizationError as exc:
            raise BridgeError(str(exc), 422) from exc
        except VaultError as exc:
            raise BridgeError(str(exc), 503) from exc
        current = self.jobs.get(app)
        if current is not None and current.task is not None and not current.task.done():
            # Another connect started while this one read the vault.
            raise BridgeError("Signing in to this connector is already under way.", 409)
        spec = ConnectorSpec(account=request.account, test_account=True)
        job = _Job(account=spec.account)
        self.jobs[app] = job
        job.task = asyncio.create_task(self._run(app, spec, client, vault, job))
        # Let the flow open its callback and the browser, so the status names the sign-in page.
        for _ in range(20):
            if job.url is not None or job.task.done():
                break
            await asyncio.sleep(0.01)
        return self.status(app)

    async def cancel(self, app: str) -> AccountStatus:
        """Stop a running sign-in (#658): Google never calls back after refusing an account, so
        the owner need not wait out the flow's three minutes. Nothing running is not an error."""
        self._known(app)
        job = self.jobs.get(app)
        if job is not None and job.task is not None and not job.task.done():
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
            # A cancelled sign-in is not a failure to show; an earlier connected account stays.
            if self.jobs.get(app) is job:
                del self.jobs[app]
        return await asyncio.to_thread(self.status, app)

    async def _run(
        self, app: str, spec: ConnectorSpec, client: Mapping[str, Any], vault: Vault, job: _Job
    ) -> None:
        def browser(url: str) -> None:
            job.url = url
            try:
                self.browser(url)
            except Exception:
                # The GUI shows the same page as a link, so a missing browser is not a failure.
                logger.warning("Could not open the system browser for Google sign-in.")

        try:
            await self.authorize(
                client,
                vault,
                oauth_account(spec.account, app),
                definitions()[app].scope,
                test_account=spec.test_account,
                browser=browser,
            )
            await asyncio.to_thread(configure, self.directory, app, spec)
        except (AuthorizationError, VaultError, ProxyConfigError) as exc:
            job.detail = str(exc)[:DETAIL_LIMIT]
        except Exception as exc:
            logger.warning("Connecting %s failed (%s).", app, type(exc).__name__)
            job.detail = "Connecting the account failed; try again."
        finally:
            job.url = None

    async def close(self) -> None:
        tasks = [job.task for job in self.jobs.values() if job.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _known(self, app: str) -> None:
        if app not in definitions():
            raise BridgeError("This connector is not added here.", 404)


def _choose_client(vault: Vault, request: AccountRequest) -> Mapping[str, Any]:
    """The client the owner chose, kept at once so a failed sign-in need not ask for it again;
    without one, the client kept from an earlier connect."""
    if request.client is not None:
        kept = _minimal(request.client)
        if not vault.exists(CLIENT) or vault.get(CLIENT) != kept:
            vault.put(CLIENT, kept)
        return kept
    if vault.exists(CLIENT):
        return vault.get(CLIENT)
    raise BridgeError("Choose your Google Desktop OAuth client file.", 422)


def _minimal(client: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only what a sign-in needs from Google's client download."""
    client_id, client_secret = parse_client(client)
    return {"installed": {"client_id": client_id, "client_secret": client_secret}}
