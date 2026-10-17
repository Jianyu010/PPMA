"""Credential-free DTOs for PPMA's own local GUI proxy (not the north contract)."""

from datetime import datetime
from typing import Any, Literal

from ppma_contracts.base import AppId, ContractModel


class BridgeModel(ContractModel, frozen=False):
    """Local management response; ignore unknown fields at the process boundary."""


class LinkRequest(BridgeModel):
    """Exactly one selection from the GUI."""

    candidate_id: AppId | None = None
    address: str | None = None

    def model_post_init(self, __context: Any) -> None:
        if (self.candidate_id is None) == (self.address is None):
            raise ValueError("choose an app or enter its address")


class AppCandidate(BridgeModel):
    """An available native app, in the existing GUI shape."""

    candidate_id: str
    name: str
    kind: Literal["native", "connector"] = "native"
    source: Literal["this_machine"] = "this_machine"
    description: str
    contract_version: str
    compatible: bool
    reason: str | None = None


class AppLink(BridgeModel):
    """A connection card, without credentials."""

    app_id: AppId
    name: str
    kind: Literal["native", "connector"] = "native"
    shares: list[str]
    status: Literal["connected", "disconnected", "not_supported"] = "disconnected"
    status_detail: str | None = None
    contract_version: str
    linked_at: datetime
    last_seen_at: datetime | None = None


class ConnectorOffer(BridgeModel):
    """A connector this install offers, and whether the owner added it (#543)."""

    app: AppId
    distribution: str
    version: str
    description: str = ""
    installed: bool
    installed_version: str | None = None
    compatible: bool
    reason: str | None = None
    source: Literal["shipped", "download"] = "shipped"


class DownloadState(BridgeModel):
    """Whether connectors can be downloaded from this install's own signed release (#543)."""

    state: Literal["available", "rolling", "no_release", "no_access", "offline", "unverified"]
    release: str | None = None
