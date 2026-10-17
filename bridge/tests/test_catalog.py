"""A bad optional connector does not stop Bridge discovery or its retry loop."""

import socket
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet
from ppma_bridge import catalog as catalog_module
from ppma_bridge import connector_host
from ppma_bridge.catalog import Catalog, configure
from ppma_bridge.client import ContractClient
from ppma_bridge.connector_registry import definitions
from ppma_bridge.connector_specs import ConnectorSpec, oauth_account
from ppma_bridge.vault import Vault


class FakeTokens:
    async def token(self, *, force: bool = False) -> str:
        return "offline-test-token"


@pytest.mark.anyio
async def test_failed_connector_server_is_closed_and_catalog_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = ConnectorSpec(account="test", test_account=True)
    configure(tmp_path, "gcal", spec)
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())

    async def fail_start(self: object, **kwargs: object) -> None:
        raise RuntimeError("test server startup failure")

    monkeypatch.setattr(connector_host.ConnectorServer, "serve", fail_start)
    catalog = Catalog(tmp_path, vault=vault, tokens=lambda *_: FakeTokens())
    await catalog.refresh()
    assert catalog.hosts == {}
    await catalog.refresh()
    assert catalog.hosts == {}


def test_oauth_vault_slot_accepts_maximal_names_without_app_collision() -> None:
    account = "a" * 48
    one = oauth_account(account, "gcal")
    two = oauth_account(account, "gmail")
    assert len(one) <= 64
    assert len(two) <= 64
    assert one != two


@pytest.mark.anyio
async def test_discovery_failure_does_not_end_catalog_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    configure(tmp_path, "gcal", ConnectorSpec(account="test", test_account=True))
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    catalog = Catalog(tmp_path, vault=vault, tokens=lambda *_: FakeTokens())

    def broken() -> NoReturn:
        raise ImportError("optional connector unavailable")

    monkeypatch.setattr(catalog_module, "definitions", broken)
    await catalog.refresh()
    await catalog.refresh()
    assert catalog.hosts == {}
    monkeypatch.setattr(catalog_module, "definitions", definitions)
    try:
        await catalog.refresh()
        assert "gcal" in catalog.hosts
        host = catalog.hosts["gcal"]
        monkeypatch.setattr(catalog_module, "definitions", broken)
        await catalog.refresh()
        assert catalog.hosts["gcal"] is host
    finally:
        for host in catalog.hosts.values():
            await host.stop()


@pytest.mark.anyio
async def test_partial_host_construction_closes_bound_socket_and_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address: list[str] = []
    closed: list[ContractClient] = []
    original = ContractClient.aclose

    def fail_pairing(*args: Any, **kwargs: Any) -> NoReturn:
        address.append(str(args[3]))
        raise RuntimeError("pairing construction failed")

    async def close(client: ContractClient) -> None:
        closed.append(client)
        await original(client)

    monkeypatch.setattr(connector_host, "NativePairing", fail_pairing)
    monkeypatch.setattr(ContractClient, "aclose", close)
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(RuntimeError, match="pairing construction failed"):
        await connector_host.HostedConnector.create(
            definitions()["gcal"],
            ConnectorSpec(account="test", test_account=True),
            tmp_path / "app",
            vault,
            FakeTokens(),
        )
    assert len(closed) == 1
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", urlsplit(address[0]).port))
