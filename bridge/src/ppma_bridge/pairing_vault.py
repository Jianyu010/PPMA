"""Keep a connector's north credential encrypted alongside its upstream authorization."""

from typing import Any

from ppma_bridge.vault import Vault, VaultError


class VaultConnection:
    """Implements the App SDK storage seam without exposing vault internals to Apps."""

    def __init__(self, vault: Vault, app: str) -> None:
        self.vault = vault
        self.name = f"pairing-{app}"

    def read(self) -> dict[str, Any] | None:
        try:
            return self.vault.get(self.name) if self.vault.exists(self.name) else None
        except VaultError as exc:
            raise OSError("The encrypted App connection could not be read.") from exc

    def write(self, connection: dict[str, str]) -> None:
        try:
            self.vault.put(self.name, dict(connection))
        except VaultError as exc:
            raise OSError("The encrypted App connection could not be saved.") from exc

    def clear(self) -> None:
        self.vault.delete(self.name)
