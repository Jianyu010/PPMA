"""Credential-free DTOs for PPMA's own local GUI proxy (not the north contract)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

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
    # The ledger's traffic stamps (#1137), overlaid by PPMA: when an event from this app was
    # last recorded and when a command to it was last issued. The bridge reports metadata only,
    # so a card straight from it has neither.
    last_event_at: datetime | None = None
    last_command_at: datetime | None = None
    # Whether those stamps are the ledger's truth (null then means "no traffic") or merely
    # absent because a degraded read served the bridge's metadata-only card (#1137 review F3).
    traffic_known: bool = False


class FolderRequest(BridgeModel):
    """One folder a linked app should start or stop watching (#663)."""

    path: str = Field(min_length=1, max_length=4096)


class Folders(BridgeModel):
    """The folders a linked app watches (the code connector's *Repositories*)."""

    label: str = Field(max_length=60)
    folders: list[str]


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


class AccountRequest(BridgeModel):
    """Connect an added connector's account (#543): the owner's Google Desktop OAuth client file
    (omitted to reuse the one kept from an earlier connect), a local account name, and the
    owner's declaration that it is a test account."""

    account: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    test_account: Literal[True]
    client: dict[str, Any] | None = None


class AccountStatus(BridgeModel):
    """Where connecting a connector's account stands; never a token or a client secret."""

    app: AppId
    state: Literal["none", "waiting", "connected", "failed"]
    account: str | None = None
    has_client: bool = False
    url: str | None = None
    detail: str | None = Field(default=None, max_length=300)


class ConfirmationChoice(BridgeModel):
    """One button on a confirmation, and what pressing it does."""

    label: str = Field(max_length=200)
    effect: str = Field(default="", max_length=1000)


class PendingConfirmation(BridgeModel):
    """A command a linked app is waiting on the owner for (#1650); words as its window says them."""

    app: AppId
    command_id: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
    tool: str = Field(max_length=200)
    heading: str = Field(max_length=4000)
    prompt: str = Field(max_length=50_000)
    choices: list[ConfirmationChoice] = Field(max_length=10)
    rationale: str | None = Field(default=None, max_length=4000)
    decision_id: str | None = Field(default=None, max_length=64)
    space: str | None = Field(default=None, max_length=64)
    occurred_at: datetime | None = None
    expires_at: datetime | None = None
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class ConfirmationAnswer(BridgeModel):
    """The owner's answer, tied to the digest of the words they saw."""

    action: Literal["allow", "dont_allow", "dismiss"]
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class ConfirmationResult(BridgeModel):
    """What the app recorded: ``executed``, ``rejected``, ``dismissed``, ``expired``, ``failed``."""

    command_id: str
    status: str | None = None
