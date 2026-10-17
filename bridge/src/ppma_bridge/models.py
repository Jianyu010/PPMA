"""Local GUI and native pairing shapes (not additions to the north contract)."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from ppma_contracts.base import AppId
from ppma_contracts.manifest import AppManifest


class LinkRequest(BaseModel):
    """Exactly one selection from the GUI."""

    candidate_id: AppId | None = None
    address: str | None = None

    @model_validator(mode="after")
    def one_selection(self) -> Self:
        if (self.candidate_id is None) == (self.address is None):
            raise ValueError("choose an app or enter its address")
        return self


class Discovery(BaseModel):
    """Owner-readable discovery file; pairing key never reaches the browser."""

    app_id: AppId
    address: str
    pairing_key: str = Field(min_length=32, repr=False)


class Descriptor(BaseModel):
    """Native app's pairing declaration."""

    protocol: int
    contract_version: str
    manifest: AppManifest


class AppCandidate(BaseModel):
    """An available native app, in the existing GUI shape."""

    candidate_id: str
    name: str
    kind: Literal["native"] = "native"
    source: Literal["this_machine"] = "this_machine"
    description: str
    contract_version: str
    compatible: bool
    reason: str | None = None


class AppLink(BaseModel):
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


class SavedLink(BaseModel):
    """Bridge-owned metadata; PPMA keeps manifests and credential hashes itself."""

    link: AppLink
    address: str
    ppma_url: str
    space: str


class NativeStatus(BaseModel):
    """Observed live stream state from the app's client."""

    linked: bool
    connected: bool
    ppma_url: str | None = None
    space: str | None = None
    last_seen_at: datetime | None = None
