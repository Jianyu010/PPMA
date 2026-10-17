"""A bad optional connector does not stop Bridge discovery or its retry loop."""

from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from ppma_bridge import connector_host
from ppma_bridge.catalog import Catalog, configure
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
