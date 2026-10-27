"""Enable configured connectors in the Bridge process and close only their own resources."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path

from filelock import FileLock
from pydantic import TypeAdapter

from ppma_bridge.connector_host import HostedConnector
from ppma_bridge.connector_registry import definitions
from ppma_bridge.connector_specs import ConnectorDefinition, ConnectorSpec, oauth_account
from ppma_bridge.google.auth import GoogleAuth
from ppma_bridge.google.http import Tokens
from ppma_bridge.sdk.dialogs import Asker
from ppma_bridge.sdk.files import write_private
from ppma_bridge.vault import Vault

logger = logging.getLogger(__name__)
TokenFactory = Callable[[ConnectorDefinition, ConnectorSpec, Vault], Tokens]


def configured(directory: Path) -> dict[str, ConnectorSpec]:
    """The connectors whose account is connected; an unreadable file counts as none."""
    path = directory / "connectors.json"
    try:
        return TypeAdapter(dict[str, ConnectorSpec]).validate_json(
            path.read_text(encoding="utf-8") if path.exists() else "{}"
        )
    except (OSError, ValueError):
        return {}


def configure(directory: Path, name: str, spec: ConnectorSpec) -> None:
    """CLI-side metadata update; all credential material is already in the vault."""
    if name not in definitions():
        raise ValueError("unknown connector")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "connectors.json"
    with FileLock(directory / "connectors.lock"):
        saved = TypeAdapter(dict[str, ConnectorSpec]).validate_json(
            path.read_text(encoding="utf-8") if path.exists() else "{}"
        )
        saved[name] = spec
        write_private(path, {key: value.model_dump(mode="json") for key, value in saved.items()})


class Catalog:
    """No domain branches: definitions wire a manifest, authorization and sync implementation."""

    def __init__(
        self,
        directory: Path,
        *,
        asker: Asker,
        vault: Vault | None = None,
        tokens: TokenFactory | None = None,
        webhook_key: str | None = None,
    ) -> None:
        """``asker`` shows every hosted connector's asked commands to the owner (#1607)."""
        self.directory = directory
        self.asker = asker
        self.vault = vault
        self.tokens = tokens or (
            lambda definition, spec, store: GoogleAuth(
                store, oauth_account(spec.account, definition.manifest().app), definition.scope
            )
        )
        self.webhook_key = webhook_key
        self.hosts: dict[str, HostedConnector] = {}
        self._warned: set[tuple[str, str]] = set()

    async def refresh(self) -> None:
        """Configuration changes are atomic; a malformed file cannot take native linking down."""
        path = self.directory / "connectors.json"
        try:
            configs = TypeAdapter(dict[str, ConnectorSpec]).validate_json(
                path.read_text(encoding="utf-8") if path.exists() else "{}"
            )
        except (OSError, ValueError):
            logger.warning("Invalid connector configuration; existing connectors stay running.")
            return
        try:
            installed = definitions()
        except Exception as exc:
            warning = ("discovery", type(exc).__name__)
            if warning not in self._warned:
                logger.warning(
                    "Connector discovery failed (%s); existing connectors stay running.", warning[1]
                )
                self._warned.add(warning)
            return
        for name, spec in configs.items():
            if name not in installed:
                continue
            current = self.hosts.get(name)
            if current is not None and current.spec == spec:
                continue
            if current is not None:
                await current.stop()
                del self.hosts[name]
            host = None
            try:
                if self.vault is None:
                    self.vault = Vault(self.directory / "vault")
                definition = installed[name]
                host = await HostedConnector.create(
                    definition,
                    spec,
                    self.directory / "connectors" / name / _identity(spec),
                    self.vault,
                    self.tokens(definition, spec, self.vault),
                    asker=self.asker,
                    webhook_key=self.webhook_key,
                )
                await host.start()
                self.hosts[name] = host
            except Exception as exc:
                if host is not None:
                    await host.stop()
                warning = (name, type(exc).__name__)
                if warning not in self._warned:
                    logger.warning("Connector %s could not start (%s).", *warning)
                    self._warned.add(warning)
        for name in list(self.hosts):
            # A removed connector (#543) stops too; its configuration and vault entries stay.
            if name not in configs or name not in installed:
                await self.hosts.pop(name).stop()

    async def run(self) -> None:
        try:
            while True:
                await self.refresh()
                await asyncio.sleep(2)
        finally:
            await asyncio.gather(
                *(host.stop() for host in self.hosts.values()), return_exceptions=True
            )
            self.hosts.clear()


def _identity(spec: ConnectorSpec) -> str:
    """Changing upstream/account starts a separate cursor and SDK store, never mixing facts."""
    identity = {"account": spec.account, "api_url": spec.api_url, "options": spec.options}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
