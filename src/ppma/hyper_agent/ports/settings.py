"""Internal runtime-engine settings port; not part of the published north contract."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Slot = Literal["main", "system1"]
Purpose = Literal["intake", "extract", "judging", "deciding", "chat", "vision"]
PURPOSES: tuple[Purpose, ...] = ("intake", "extract", "judging", "deciding", "chat", "vision")
Kind = Literal["openai", "claude-code", "codex", "opencode", "jiuwenswarm-a2a"]
Trust = Literal["local", "approved-cloud", "cloud"]
Label = Literal["health", "financial", "personal"]
Session = Literal["same", "fresh"]
"""How codex answers the Core's asks (#1199): ``same`` resumes one session per task so the
provider's prompt cache holds, sending only what changed; ``fresh`` starts a new one every ask."""


class TokenPrices(BaseModel):
    """What the owner says a million tokens cost, in USD, for one slot (#1861).

    An engine that reports tokens and no money leaves ``cost_usd`` unknown, and the owner is the
    only one who knows the price. Every field is optional: ``None`` means *not priced*, which is
    not ``0`` — an explicit zero is a real answer ("this endpoint is free"), and the record layer
    keeps the two apart exactly as ``Usage.cost_known`` does for provider-reported money.

    Cache **writes** have no price of their own: an OpenAI-compatible provider bills a write as
    ordinary input, so the estimate charges them at ``input_usd_per_million``. A provider that
    charges a write premium is not modelled, and the spec says so rather than a fourth field
    quietly changing what the owner typed.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    input_usd_per_million: float | None = Field(default=None, ge=0)
    output_usd_per_million: float | None = Field(default=None, ge=0)
    cache_read_usd_per_million: float | None = Field(default=None, ge=0)

    def priced(self) -> bool:
        """Whether the owner priced at least one component."""
        return any(
            value is not None
            for value in (
                self.input_usd_per_million,
                self.output_usd_per_million,
                self.cache_read_usd_per_million,
            )
        )


class EngineUpdate(BaseModel):
    """Settings supplied by a local setup UI; an omitted key preserves the old key."""

    model_config = ConfigDict(extra="forbid")

    kind: Kind | None
    base_url: str | None = None
    model: str | None = None
    prices: TokenPrices | None = None
    """The owner's own token prices (#1861) for estimating a cost the engine never reported.
    Omitted or empty clears them: a save replaces the slot's settings, as every other field does."""
    api_key: str | None = Field(default=None, repr=False)
    clear_api_key: bool = False
    allow_insecure_http: bool = False
    session: Session | None = None
    """Codex only (#1199); omitted means ``same``. Any other backend refuses it."""
    a2a_attested: bool = False
    """JiuwenSwarm only (#807): the owner attests that the pinned gateway runs with tools
    disabled or read-only and does not expose reasoning as working state. A JiuwenSwarm
    backend cannot be saved without it; this is an attestation, not remote proof."""
    forget: bool = False
    """With ``kind=None`` only (#1344): also erase the slot's remembered backends, pins and
    API key. A plain ``kind=None`` disconnects and keeps them for the next reconnect."""
    expected_revision: int | None = Field(default=None, ge=0)
    """The ``settings_revision`` this save was based on (#1464). A newer slot refuses it with
    409 instead of silently overwriting another window's change; omitted keeps #289 semantics."""


class RememberedEngine(BaseModel):
    """A backend's last saved settings in a slot, kept while the slot uses another (#904).

    Switching the slot back offers them again; ``has_api_key`` says the slot's API key is
    still in the keychain for this ``base_url``. Never a credential.
    """

    base_url: str | None = None
    model: str | None = None
    allow_insecure_http: bool = False
    has_api_key: bool = False
    session: Session | None = None
    a2a_attested: bool = False
    prices: TokenPrices | None = None
    """The token prices saved with this backend (#1861), offered again when the slot returns."""


class EngineView(BaseModel):
    """Safe settings and connection status, with no credentials or prompts."""

    slot: Slot
    kind: Kind | None
    base_url: str | None = None
    model: str | None = None
    prices: TokenPrices | None = None
    """The owner's own token prices for this slot (#1861); ``None`` when none are set."""
    allow_insecure_http: bool = False
    has_api_key: bool = False
    session: Session | None = None
    """Codex's session mode (#1199); ``None`` for every other backend."""
    a2a_attested: bool = False
    """JiuwenSwarm's deployment attestation (#807); ``False`` for every other backend."""
    status: Literal["not_configured", "untested", "works", "failing"]
    detail: str | None = None
    trust: Trust = "cloud"
    """The engine's trust level (ADR-0033 decision 6): what it may see is ``cleared``."""
    cleared: list[Label] = Field(default_factory=list)
    """The sensitive labels this engine is cleared for; ``general`` always goes through."""
    trust_source: Literal["owner", "default"] = "default"
    """``owner``: pinned in the app for this engine; ``default``: the install's default."""
    trust_kept_from: str | None = None
    """The provider whose pin this slot kept when it switched to this one, until the owner
    reviews it (#789): sets the trust again, keeping or changing it. ``None``: nothing to review."""
    remembered: dict[Kind, RememberedEngine] = Field(default_factory=dict)
    """Per backend, its last saved settings in this slot, the current one included (#904)."""
    settings_revision: int = 0
    """The slot's persisted settings revision (#1464): it moves only when the settings do, so a
    health poll never looks like a change. A file written before #1464 starts at 0."""
    profile_id: str | None = None
    """The saved connection this slot was last activated from; ``None`` once the owner saves
    settings by hand, so ``当前`` is never claimed after the slot stopped matching it."""
    profile_name: str | None = None
    profile_revision: int | None = None
    """The saved connection's revision at activation: what this slot is actually running."""
    profile_outdated: bool = False
    """That saved connection has since been updated; switch again to apply its new content."""


class TrustUpdate(BaseModel):
    """The owner's trust for one slot's engine; ``cleared`` omitted means the level's defaults.

    ``trust`` ``None`` drops the pin, so the slot falls back to the install's default (cloud
    unless ``--agent-trust`` says otherwise). Never inferred from an engine's address.
    """

    model_config = ConfigDict(extra="forbid")

    trust: Trust | None
    cleared: list[Label] | None = None


class DispatchAgentView(BaseModel):
    """One dispatch agent of the roster: a detected CLI or a configured openai slot (#855).

    ``id`` is the CLI kind (``claude-code``, ``codex``, ``opencode``) or the slot name of an
    ``openai`` engine; ``workspace`` says whether it can edit files in a dispatch workspace.
    No credentials and no model choice travel here.
    """

    id: str
    kind: Kind
    available: bool
    checked_in: bool = False
    detail: str | None = None
    workspace: bool = False
    trust: Trust = "cloud"
    cleared: list[Label] = Field(default_factory=list)
    trust_source: Literal["owner", "slot", "default"] = "default"
    model: str | None = None


class DispatchCheckIn(BaseModel):
    """The owner's check-in of one dispatch agent; the next dispatch reads it, no restart."""

    model_config = ConfigDict(extra="forbid")

    checked_in: bool
    authorization: TrustUpdate | None = None
    """Explicit CLI-only authorization; omitted preserves it, trust=None removes the pin."""
    model: str | None = Field(default=None, max_length=256)
    """Explicit CLI mission model; omitted preserves it, null restores tier-based selection."""


class SettingsConflict(ValueError):
    """A save was based on a stale ``settings_revision``: re-read the slot, then retry (#1464)."""


class PurposeRouteUpdate(BaseModel):
    """Optional advanced route. A null slot resets to the unified main-agent default (#857).

    Effort overrides only asks on this route; an explicitly configured thinking switch
    is for OpenAI-compatible endpoints that accept enable_thinking, not a silent CLI no-op.
    """

    model_config = ConfigDict(extra="forbid")

    slot: Slot | None = None
    effort: Literal["low", "medium", "high"] | None = None
    thinking: bool | None = None


class PurposeRouteView(PurposeRouteUpdate):
    """Safe per-purpose settings and measured successful asks since process start."""

    purpose: Purpose
    asks: int = 0
    calls: int = 0
    mean_latency_ms: float | None = None
    cost_usd: float | None = None
    """None means at least one ask had unknown provider cost, never free."""


class EngineSettings(Protocol):
    """Only the operations the local settings HTTP router needs."""

    def views(self) -> list[EngineView]: ...

    def purposes(self) -> list[PurposeRouteView]: ...

    def set_purpose(self, purpose: Purpose, change: PurposeRouteUpdate) -> PurposeRouteView: ...

    def update(self, slot: Slot, change: EngineUpdate) -> EngineView: ...

    def set_trust(self, slot: Slot, change: TrustUpdate) -> EngineView: ...

    def dispatch_agents(self) -> list[DispatchAgentView]: ...

    def set_dispatch(self, agent_id: str, change: DispatchCheckIn) -> DispatchAgentView: ...

    async def test(self, slot: Slot) -> EngineView: ...

    async def probe(self, slot: Slot, change: EngineUpdate) -> EngineView: ...

    async def refresh_health(self) -> list[EngineView]: ...

    async def discover_models(self, kind: Kind) -> dict[str, list[str] | str]: ...
