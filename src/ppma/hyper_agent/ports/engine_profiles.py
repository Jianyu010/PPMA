"""Saved named API connections (engine profiles); internal port, not the north contract (#1464).

A profile is a versioned, named snapshot of one OpenAI-compatible endpoint — name, URL, model and
an independent credential — that the owner saves once and can switch a slot back to without
retyping the key. The registry, the keychain entries and the recovery journal live in
``ppma.bootstrap``; this module holds only the boundary models and the Protocol the local settings
API needs, so the API never imports bootstrap and never sees a secret.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ppma.hyper_agent.ports.settings import EngineView, Slot

MAX_PROFILE_NAME = 64
"""Longest accepted profile name, in Unicode characters (trimmed before counting)."""

MAX_PROFILES = 100
"""Most saved connections one install keeps; a further save is refused, never silently pruned."""


class _Closed(BaseModel):
    """A request model that refuses unknown fields, so a typo is a 422 and never a silent drop."""

    model_config = ConfigDict(extra="forbid")


class ProvidedCredential(_Closed):
    """A key typed into the form; it travels in this request only and is never echoed back."""

    kind: Literal["provided"]
    api_key: str = Field(min_length=1, max_length=8192, repr=False)


class SlotCredential(_Closed):
    """Copy the key the named slot is using (``保存当前连接``), checked against its revision."""

    kind: Literal["slot"]
    slot: Slot
    expected_slot_revision: int = Field(ge=0)


class ProfileCredential(_Closed):
    """Copy another saved connection's key, checked against that profile's revision."""

    kind: Literal["profile"]
    profile_id: str = Field(min_length=1, max_length=64)
    expected_profile_revision: int = Field(ge=0)


class NoCredential(_Closed):
    """Save an endpoint that needs no key, explicitly — never an empty string posing as one."""

    kind: Literal["none"]


type CredentialSource = Annotated[
    ProvidedCredential | SlotCredential | ProfileCredential | NoCredential,
    Field(discriminator="kind"),
]
"""Where the saved connection's credential comes from (#1464 §6); no implicit reuse."""


class ProfileCreate(_Closed):
    """Save the submitted form or a slot's current connection as a new named profile."""

    name: str = Field(max_length=MAX_PROFILE_NAME * 4)
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    allow_insecure_http: bool = False
    credential: CredentialSource
    tier: int | None = Field(default=None, ge=0, le=2)


class ProfileUpdate(_Closed):
    """Replace a saved connection's content; a new credential revision, never an in-place edit."""

    name: str | None = Field(default=None, max_length=MAX_PROFILE_NAME * 4)
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    allow_insecure_http: bool = False
    credential: CredentialSource
    tier: int | None = Field(default=None, ge=0, le=2)
    expected_revision: int = Field(ge=0)


class ProfileRename(_Closed):
    """Change only the name; the credential and the running connection are untouched."""

    name: str = Field(max_length=MAX_PROFILE_NAME * 4)
    expected_revision: int = Field(ge=0)


class ProfileActivation(_Closed):
    """Switch one slot to a saved connection's full snapshot, checked on both revisions."""

    profile_id: str = Field(min_length=1, max_length=64)
    expected_profile_revision: int = Field(ge=0)
    expected_slot_revision: int = Field(ge=0)


class ProfileView(BaseModel):
    """One saved connection as the browser may see it: no secret and no credential reference."""

    id: str
    revision: int
    name: str
    kind: Literal["openai"] = "openai"
    base_url: str
    model: str
    allow_insecure_http: bool = False
    created_at: datetime
    updated_at: datetime
    credential_state: Literal["present", "absent", "unavailable"]
    """``present`` only after a timestamped write or read; never inferred from metadata."""
    credential_checked_at: datetime | None = None
    used_by: list[Slot] = Field(default_factory=list)
    """The slots currently running this profile; a delete while any names it is refused."""
    tier: int | None = Field(default=None, ge=0, le=2)


class ActiveProfileView(BaseModel):
    """The source marker of one slot: which saved connection it was last activated from."""

    slot: Slot
    id: str
    name: str
    revision: int
    outdated: bool = False
    """The saved connection was updated after this slot took its snapshot; switch again to apply."""


class ProfileList(BaseModel):
    """The saved connections, the registry revision and every slot's current source marker."""

    revision: int
    items: list[ProfileView] = Field(default_factory=list)
    active: dict[Slot, ActiveProfileView | None] = Field(default_factory=dict)
    pending_cleanup: list[str] = Field(default_factory=list)
    """Saved connections whose delete is complete except for the keychain entry (retry)."""
    problems: list[str] = Field(default_factory=list)
    """Fixed, non-secret reasons an unreadable saved item was isolated rather than loaded."""


class ProfileDeletion(BaseModel):
    """The outcome of a delete: done, or metadata gone and the credential cleanup still pending."""

    id: str
    status: Literal["deleted", "pending_cleanup"]


class ProfileError(Exception):
    """Base for the profile operations' fixed, readable failures (never carries a secret)."""


class ProfileNotFound(ProfileError):
    """No saved connection with that id (404)."""


class ProfileConflict(ProfileError):
    """A revision, name or in-use collision the caller must resolve by re-reading (409)."""

    def __init__(self, reason: str, *, slots: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.slots: tuple[str, ...] = slots
        """For an in-use delete: the slots that still run the profile, named for the owner."""


class ProfileUnavailable(ProfileError):
    """The keychain, the settings file or the runtime build failed; retry may succeed (503)."""


class AccountStore(Protocol):
    """Native credential store keyed by account name; slots and profile references share it.

    A profile's credential lives under its own random account (``profile:<id>:credential:<rev>``),
    so two saved connections can hold different keys for the same URL and neither overwrites the
    other. The same operations serve a slot's account (``main``/``system1``), which keeps the
    pre-#1464 path working.
    """

    def get(self, account: str) -> str | None: ...

    def set(self, account: str, value: str) -> None: ...

    def delete(self, account: str) -> None: ...


class EngineProfiles(Protocol):
    """Only the operations the local engine-profile HTTP router needs."""

    def profiles(self) -> ProfileList: ...

    def create_profile(
        self, change: ProfileCreate, idempotency_key: str | None = None
    ) -> ProfileView: ...

    def update_profile(self, profile_id: str, change: ProfileUpdate) -> ProfileView: ...

    def rename_profile(self, profile_id: str, change: ProfileRename) -> ProfileView: ...

    def activate_profile(
        self, slot: Slot, change: ProfileActivation, idempotency_key: str | None = None
    ) -> EngineView: ...

    def delete_profile(self, profile_id: str, expected_revision: int) -> ProfileDeletion: ...
