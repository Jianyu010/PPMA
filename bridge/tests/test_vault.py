"""Tokens remain encrypted across restarts; corruption and unsafe keyrings fail closed."""

from pathlib import Path
from typing import Any

import keyring
import pytest
from cryptography.fernet import Fernet
from ppma_bridge.vault import Vault, VaultError


def test_vault_is_encrypted_durable_and_authenticated(tmp_path: Path) -> None:
    key = Fernet.generate_key()
    directory = tmp_path / "vault"
    vault = Vault(directory, master_key=key)
    credentials = {"access_token": "upstream-secret-test", "refresh_token": "refresh-secret-test"}
    vault.put("google-test", credentials)
    assert "secret-test" not in (directory / "google-test.vault").read_text()
    assert Vault(directory, master_key=key).get("google-test") == credentials
    with pytest.raises(VaultError):
        Vault(directory, master_key=Fernet.generate_key()).get("google-test")
    (directory / "google-test.vault").write_bytes(b"tampered")
    with pytest.raises(VaultError) as error:
        vault.get("google-test")
    assert "secret-test" not in str(error.value)
    with pytest.raises(VaultError):
        vault.put("../escape", credentials)


def test_vault_refuses_plaintext_keyring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class PlaintextBackend:
        def get_password(self, *args: Any) -> str:
            raise AssertionError("an untrusted keyring must never be consulted")

    monkeypatch.setattr(keyring, "get_keyring", PlaintextBackend)
    with pytest.raises(VaultError, match="secure OS keyring"):
        Vault(tmp_path / "vault")
