"""Internal runtime-engine settings port; not part of the published north contract."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ppma.hyper_agent.ports.local_install import CandidateList, InstallJob, InstallStart

Slot = Literal["main", "system1"]
DeploymentMode = Literal["none", "managed", "external"]
"""Where a local model comes from (#773): none, PPMA's own install, or a service the owner runs."""

StrictFlag = Annotated[bool, Field(strict=True)]
"""A switch: ``true`` or ``false`` only. ``"yes"``, ``1`` and ``"on"`` are refused, not guessed.

A coerced flag is how a feature nobody turned on becomes on (A09): the owner's file, the API and
the GUI all speak booleans here, so nothing else may mean "enabled".
"""
StrictSwitchCount = Annotated[int, Field(strict=True, ge=0, le=1)]
"""How many times one request may move to its other target: 0 or 1, never a float or a bool.

Two would be a loop (local to API to local), which the design forbids (§11.1).
"""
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
    tier: int | None = Field(default=None, ge=0, le=2)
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
    tier: int | None = Field(default=None, ge=0, le=2)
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
    tier: int | None = Field(default=None, ge=0, le=2)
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


POLICY_VERSION = "local-first-switch-v4"
"""The routing policy this build implements (#773, handoff §8.3).

A saved configuration naming another version is not reinterpreted silently: it is migrated onto
the one switch (``RoutingSettings.enabled``) and flagged for an explicit save, because v4 dropped
the participation dial. The migration keeps what the old dial meant at its ends *and* in between
(§8.3.2): routing off or the API-only end become off, local-first and every old middle position
become on. An older config is therefore never turned off merely for being old.
"""


class ShadowSettings(BaseModel):
    """The owner's switch and rates for sampled local/API pair collection (#773 §18)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: StrictFlag = False
    warmup_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    steady_sample_rate: float = Field(default=0.1, ge=0.0, le=1.0)

    @field_validator("warmup_sample_rate", "steady_sample_rate", mode="before")
    @classmethod
    def _rate_is_a_number(cls, value: object) -> object:
        """A rate is a number in 0-1; a bool is not a rate."""
        if isinstance(value, bool):
            raise ValueError("a shadow sample rate must be a number, not a boolean")
        return value


class RoutingSettings(BaseModel):
    """The engine preference and routing bounds (#773 §9); not a data clearance.

    ``enabled`` is the one "local first" switch (handoff §8.3.1): on tries the local engine first
    and keeps the API as its serial fallback; off is API-only and forbids local inference,
    fallback, comparison and background generation. There is no participation dial and no middle
    position, so no percentage can leave the local engine half-used — the switch never grants a
    data clearance either way (ADR-0033). ``interactive_deadline_seconds`` is the owner-confirmed
    hard bound for one interactive reply (120 s at most), counted from the server accepting the
    request; ``local_background_deadline_seconds`` is an optional bound for a background local ask
    whose caller named no deadline of its own.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: StrictFlag = False
    policy_version: str = POLICY_VERSION
    interactive_deadline_seconds: float = Field(default=120.0, gt=0.0, le=120.0)
    local_background_deadline_seconds: float | None = Field(default=None, gt=0.0, le=1800.0)
    max_target_switches: StrictSwitchCount = 1
    shadow: ShadowSettings = Field(default_factory=ShadowSettings)
    """Read-only legacy (#773 §18): v4 cancels local/API parallel comparison in both states, so
    nothing reads this switch to start a pair and every load forces it off (handoff §8.3.4). The
    field stays only so a saved file that carries it is read, never rejected."""


class RoutingUpdate(BaseModel):
    """A partial change to the routing settings; omitted keys keep their saved value.

    ``shadow`` is not here: v4 cancels local/API parallel comparison, so no save can ask for it
    (handoff §8.3.4). ``strictness`` is not here either — the participation dial is gone, and a
    caller that still sends it is refused rather than silently mapped to an end.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: StrictFlag | None = None
    interactive_deadline_seconds: float | None = Field(default=None, gt=0.0, le=120.0)
    local_background_deadline_seconds: float | None = Field(default=None, gt=0.0, le=1800.0)
    max_target_switches: StrictSwitchCount | None = None


class CatalogSelection(BaseModel):
    """The reviewed catalog candidate the owner chose for a managed install (#773 §8.3).

    ``digest`` is the full manifest digest the catalog resolved for that variant; ``None``
    until it is resolved, and an install of an unresolved candidate is refused rather than
    guessing a digest from a page's short hash.
    """

    model_config = ConfigDict(extra="forbid")

    catalog_id: str
    variant: str
    digest: str | None = None
    context_tokens: int = Field(default=8192, ge=1024, le=131072)


class LocalEngineView(BaseModel):
    """The local model's configuration and technical state, with no credentials (#773 §9)."""

    deployment_mode: DeploymentMode = "none"
    provider: str = "ollama"
    base_url: str | None = None
    model: str | None = None
    tier: int | None = Field(default=None, ge=0, le=2)
    status: Literal["not_installed", "untested", "works", "failing", "stopped"] = "not_installed"
    detail: str | None = None
    trust: Trust = "local"
    cleared: list[Label] = Field(default_factory=list)
    catalog_selection: CatalogSelection | None = None
    installed_model: str | None = None
    """The model the newest finished install left on disk, whether or not it is still bound.

    An install record outlives the binding: detaching the engine stops routing and forgets the
    endpoint, and the weights stay where they were (§8.1), so the reminder that these bytes are
    PPMA's has to come from the record rather than from the current binding.
    """
    context_tokens: int | None = None
    """The window the running local engine reads, as far as this build has established it (§20 R13).

    Two kinds of evidence stand behind it, and the answer is the smaller of the two where both
    exist: the number PPMA asked a launcher for, which a restart hands over again, and the number
    the daemon reported it had actually loaded while the install ran. A measurement wins where both
    exist, because asking for a window is not enforcing one — but it never widens past the requested
    number, since the memory fit the install was accepted on was computed there. A measurement is
    also the only answer for a service the owner already ran, which PPMA never launched and so never
    sized: such a daemon reads 4K where the catalog advertises 40K, and the router has to know.

    With neither, this is ``None`` — a record written before the window was kept, a daemon that
    would not say, or a record for another model — which the router must not read as "small".
    """
    context_room_tokens: int | None = None
    """How many tokens of prompt the engine really takes, measured once at install (§20 R13).

    A window is not a room: a daemon loads the context it is told to and keeps a slice back for the
    answer, so a prompt at the window's size is cut in the middle and answered as if nothing had
    been lost. Measured on this build's runtime, a 4096 window took 2050 prompt tokens and an 8192
    window
    4098; the reserve is a property of the load, nothing publishes it, and the delivered ask path
    carries no ``options``, so PPMA can only measure it by asking for too much and reading back what
    it was charged. It is kept beside the window rather than replacing it because they answer
    different questions — what the engine claims, and what it did.

    ``None`` is "not established", never "zero": a daemon that would not answer the probe, a model
    loaded with a larger window than the install was verified against (so nothing was cut), or a
    record written before this was measured. Read :attr:`context_room` rather than this field, so a
    record that has no measurement still holds an ask against the window.
    """
    request_context_tokens: int | None = None
    """Native per-request num_ctx selected from reviewed geometry/RAM (ADR-0052).

    Separate from the installation's loaded window and measured input room. The router reserves
    output/framing inside this window; it must not present this request as a measurement.
    ``None`` keeps the legacy/external-provider admission rules, and for the native Ollama client
    it now also means "no window this build can size" (#2113): the request omits ``num_ctx`` so the
    daemon runs on its own default, and the router makes no room claim rather than reading the old
    4096 fallback as a measurement.
    """
    media: tuple[str, ...] | None = None
    """The media classes the bound local model reads, when this build's catalog is where it came
    from (§20 R13).

    Known wherever the installed record names this same model, whether or not PPMA started the
    daemon: unlike the window, which is about a launch, this is a claim about the model. ``None`` is
    "not known" — an attach, a model the owner already held, a record for another model — and the
    router must not read it as "reads nothing": a vision model the owner brought themselves has no
    declared classes here and keeps being asked with pictures.
    """
    runtime_version: str | None = None
    """The build of the serving runtime this model's install was proved against (§20 E04).

    Known wherever the installed record names the bound model, because it is the record's own
    observation: the daemon answered ``/api/version`` before the pull and the number was kept. It is
    the install's build, not a live reading — an owner who upgrades the runtime in place without
    reinstalling still reads the old number here, which is why the profile names the build the
    sample was drawn against rather than claiming to have measured today's. ``None`` is "not known"
    — an attach, a model the owner already held, a record for another model — and a profile whose
    runtime is unknown is its own row, never pooled with a known build's (§18.3 line 513).
    """
    removable: bool = False
    """Whether PPMA put ``installed_model``'s bytes on disk and may therefore delete them (§8.2).

    False unless a record proves it: a model the owner already held, and one whose origin could
    not be established, is theirs and is never deleted (D12). False is the default for the same
    reason — an unknown state may not lead to a deletion.
    """
    reclaimable_bytes: int | None = None
    """What deleting ``installed_model`` would free, per the publisher's manifest.

    The download size, not a measurement of the volume: it is what the chooser's manifest claimed
    and what the record was opened for. ``None`` when that is unknown, which the GUI shows as
    unstated rather than as zero.
    """

    @property
    def context_room(self) -> int | None:
        """The number of tokens of prompt to hold a local ask against (§20 R13).

        The measured room where there is one, bounded by the window this view has established: the
        room was measured against a particular load, and a daemon that has since been restarted with
        a smaller window cannot read more than that window. The window itself when no room was
        measured, which is exactly what the router did before there was a room to read.

        ``None`` means this build has established neither, and the router must not read it as
        "small" — the engine is used, with the risk §12 names, rather than refused on a number
        nobody has.
        """
        room = self.context_room_tokens
        window = self.context_tokens
        if room is None:
            return window
        if window is None:
            return room
        return min(room, window)


RouteTarget = Literal["local", "api"]
"""Which engine an attempt used, or would be tried first."""

SwitchReason = Literal[
    "timeout",
    "unreachable",
    "not-cleared",
    "out-of-time",
    "error",
    "too-large",
    "too-slow",
    "no-media",
    "text-dropped",
    "unverifiable",
    "not-qualified",
]
"""Why the reply did not use the engine that was tried first (#773 §16).

Kept to the causes the router can actually tell apart: a timeout, a transport error, a clearance
refusal, a spent bound, anything else that failed in a way the other engine could survive, and four
causes that are not failures at all. ``too-large`` is a request whose own size exceeds the window
the local engine reads, so it is never sent there to be cut (§20 R13); ``too-slow`` is a local leg
whose own measured answers take longer than one attempt's slice, so it is not started at all and the
owner does not wait out a bound that cannot be met (§20 B12, §10.3 step 2); ``no-media`` is a
request carrying an image or a PDF for a model whose catalog entry says it reads neither, so the
attachment would be dropped or the call refused at the engine (§20 R13); ``text-dropped`` is a
request carrying more inline text than one chat message may show, which the adapter answers by
putting a note where the file was, so the engine would be asked about a file it is never given
(§20 R13). The last is not a claim that the API reads the file — the API leg renders the same note
when it shares the adapter — and the promise is the narrower, exact one: the local engine is never
the one asked a question it cannot see. ``unverifiable`` is an ask whose answer shape asserts
something this build's shape checker does not implement (``uniqueItems``, ``contains``, a
``format`` outside the five it reads, ...), so a local answer that passed would look conforming
while the model that owns the schema could still refuse it (#2117). "Naming which one happened" is
what makes a switch explainable; the labels, prompts and answers that caused it are never part of
this.
"""


class RoutingCounts(BaseModel):
    """How routing actually answered, counted since this process started (#773 §16).

    Counts only: which engine was tried first, which one answered, how often the other one answered
    instead, how often the local model was passed over before it was asked at all, and the reason
    kept for the latest of those. No request id, task text, label, prompt or answer is kept, so
    these numbers can be shown to the owner and cannot leak what was asked. They are read live,
    never persisted: a restart starts from zero, and nothing here is used to decide routing.
    """

    model_config = ConfigDict(extra="forbid")

    asks: int = 0
    """Asks this router handled with routing engaged — off or unattached asks are not counted."""
    first_api: int = 0
    first_local: int = 0
    answered_api: int = 0
    answered_local: int = 0
    switched: int = 0
    """Answered by other than the dial's first target — after a failure, or after a step-2 filter.

    A filter removes the local leg from the order before anything is sent, so an ask it dropped and
    the API then answered is counted here too. This counts the replies that came from the other
    engine, never the failures: ``not_asked`` says how many of this process's asks were dropped
    before the local model could be tried at all.
    """
    not_asked: int = 0
    """Asks where a step-2 filter kept the local model from being asked at all (§20 R13, B12).

    One of ``too-large``, ``no-media``, ``text-dropped``, ``unverifiable`` or ``too-slow`` removed
    the local leg before anything was sent, so nothing was tried and nothing failed. Counted
    whatever answered afterwards — the API, or nobody — because "the local model was never asked"
    is true either way.
    This needs a count of its own: when the API then fails, that failure is what ``reasons``
    records, and the filter that came first is no longer visible in that counter.
    """
    failed: int = 0
    """No target answered: every switchable attempt failed, or the bound left no slice."""
    reasons: dict[str, int] = Field(default_factory=dict)
    """Reason names, each counted once per ask that recorded one: a failure, or a step-2 filter."""
    last_reason: SwitchReason | None = None
    """Why the local model was last passed over, or the failure that ended the first attempt.

    A step-2 filter sets this too, on an ask the local model was never handed and the API answered,
    so it means "why this reply did not use the local model", not "what broke"; ``None`` until one
    is recorded.
    """
    last_at: datetime | None = None
    last_latency_ms: int | None = None
    """How long the last routed ask took, in whole milliseconds: the reply's own latency (§16).

    Measured from the moment the router started its first attempt to the answer, or to the last
    failure — the same origin ``interactive_deadline_seconds`` counts from, so the number can be
    read against the bound it had to stay inside. What it is not: a model time, a time to first
    token, or a separation of the engine's own queueing from the network. The filters that ran
    before the first send are outside it, since they are not part of what the owner waited for.

    ``None`` until a routed ask has happened, and never a zero standing in for "not measured": the
    field describes the last ask, so an ask that could not be timed clears it rather than leaving
    an older duration beside a newer ``last_at``.
    """


class RoutingView(BaseModel):
    """What the settings UI reads: the preference, the local engine and what it may fall back to.

    ``api_ready`` says a main target exists at all; ``shared_engine`` says that target and the local
    engine are the same server and model, which is one target rather than two (#773 E03, E05).
    """

    settings: RoutingSettings
    local: LocalEngineView
    api_ready: bool
    """Whether the ``main`` slot is configured — not whether an HTTP LLM API answers.

    The name is the older vocabulary of a slot that was always an API. A ``main`` slot can now be
    an OpenAI-compatible API, a CLI (``claude-code``, ``codex``, ``opencode``) or the JiuwenSwarm
    gateway, and all of them answer a converse ask, so this is "a main target exists". What it
    gates is the GUI's "no engine is configured" message, never a claim that the peer speaks
    HTTP or holds a model name. The local engine is not a candidate: ``Kind`` has no local
    member, so the local model can never be reported as this peer (#773 E03).
    """

    shared_engine: bool = False
    """The local binding is the same endpoint and model as the ``main`` API slot (#773 E05).

    Two roles are independent fallbacks only if they are different engines. Pointing the local
    binding at the API engine's own URL and model makes every "switch" a no-op that would still be
    counted and shown as redundancy, so the card has to say so instead of pretending (§7: "the two
    roles must not pass the same endpoint/model off as independent backups"). Only an
    OpenAI-compatible ``main`` can match: a CLI or the A2A gateway is never this local engine.

    What this does not do is rewrite the switch: routing still offers the second target and still
    counts the attempt, because deciding that an overlap removes a target changes the fallback
    rules themselves (§10) rather than reading them. This is the reading, and the sentence.
    """

    migration_required: bool = False
    """A saved older feature config waits for the owner's explicit save (A09)."""
    legacy_policy_version: str | None = None


class LocalAttach(BaseModel):
    """The owner connecting a local service that is already running (#773 §8.2).

    Attaching records a binding and probes it; it never downloads anything, so it is the path
    for a runtime the owner installed and started themselves. ``enable`` switches routing on in
    the same save, because an explicit attach is the owner opting in — the shipped default stays
    off, and the dial remains a preference rather than a clearance.
    """

    model_config = ConfigDict(extra="forbid")

    mode: DeploymentMode = "external"
    provider: str = "ollama"
    base_url: str
    model: str
    enable: StrictFlag = True


class LocalSelectionUpdate(BaseModel):
    """The owner picking one reviewed candidate, before anything is installed (#773 §8.3).

    ``snapshot_id`` is the reading the choice was made against. A different reading now means the
    machine changed (freed or used disk, another volume), so the choice is refused and the chooser
    has to be shown again rather than silently keeping a size that no longer fits. Choosing does
    not install, bind, start or enable anything: it records intent for a later install step.
    """

    model_config = ConfigDict(extra="forbid")

    catalog_id: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    context_tokens: int | None = Field(default=None, ge=1024, le=131072)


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

    def routing(self) -> RoutingView: ...

    def set_routing(self, change: RoutingUpdate) -> RoutingView: ...

    def attach_local(self, change: LocalAttach) -> RoutingView: ...

    async def detach_local(self) -> RoutingView: ...

    async def delete_local_model(self) -> LocalEngineView: ...

    async def probe_local(self) -> LocalEngineView: ...

    async def restore_local(self) -> LocalEngineView: ...

    def local_candidates(self) -> CandidateList: ...

    def select_local_candidate(self, change: LocalSelectionUpdate) -> RoutingView: ...

    def routing_counts(self) -> RoutingCounts: ...

    async def start_install(self, change: InstallStart) -> InstallJob: ...

    def install(self, job_id: str) -> InstallJob: ...

    def installs(self) -> tuple[InstallJob, ...]: ...

    def cancel_install(self, job_id: str) -> InstallJob: ...

    def resume_install(self, job_id: str) -> InstallJob: ...

    def attach_install(self, job_id: str) -> RoutingView: ...
