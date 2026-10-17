"""Local GUI and native pairing shapes (not additions to the north contract)."""

from datetime import datetime
from typing import Any, Literal

from ppma_contracts.base import AppId, ContractModel
from ppma_contracts.manifest import AppManifest


class BridgeModel(ContractModel):
    """Mutable local model with the same tolerant parsing as public contract models."""

    model_config = {**ContractModel.model_config, "frozen": False}


class LinkRequest(BridgeModel):
    """Exactly one selection from the GUI."""

    candidate_id: AppId | None = None
    address: str | None = None

    def model_post_init(self, __context: Any) -> None:
        if (self.candidate_id is None) == (self.address is None):
            raise ValueError("choose an app or enter its address")


class Discovery(BridgeModel):
    """Owner-readable discovery file; pairing key never reaches the browser."""

    app_id: AppId
    address: str
    pairing_key: str

    def model_post_init(self, __context: Any) -> None:
        if len(self.pairing_key) < 32:
            raise ValueError("pairing key must be at least 32 characters")

    def __repr_args__(self) -> Any:
        return (
            (name, value)
            for name, value in super().__repr_args__()
            if name != "pairing_key"
        )


class Descriptor(BridgeModel):
    """Native app's pairing declaration."""

    protocol: int
    contract_version: str
    manifest: AppManifest


class AppCandidate(BridgeModel):
    """An available native app, in the existing GUI shape."""

    candidate_id: str
    name: str
    kind: Literal["native"] = "native"
    source: Literal["this_machine"] = "this_machine"
    description: str
    contract_version: str
    compatible: bool
    reason: str | None = None


class AppLink(BridgeModel):
    """A connection card, without credentials."""

    app_id: AppId
    name: str
    kind: Literal["native"] = "native"
    shares: list[str]
    status: Literal["connected", "disconnected", "not_supported"] = "disconnected"
    status_detail: str | None = None
    contract_version: str
    linked_at: datetime
    last_seen_at: datetime | None = None


class SavedLink(BridgeModel):
    """Bridge-owned metadata; PPMA keeps manifests and credential hashes itself."""

    link: AppLink
    address: str
    ppma_url: str
    space: str


class NativeStatus(BridgeModel):
    """Observed live stream state from the app's client."""

    linked: bool
    connected: bool
    ppma_url: str | None = None
    space: str | None = None
    last_seen_at: datetime | None = None
