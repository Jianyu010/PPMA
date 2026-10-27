"""App manifest and execution policy (docs/contract.md §5, §6).

The manifest declares what an app can do: the events it emits, the tools (commands) it accepts,
the resources it owns, and the execution-policy defaults that seed its per-tool policy table.

The shapes mirror MCP's Tool / Resource templates so a generic bridge can expose any app as an
MCP server (ADR-0005). MCP's camelCase names (``inputSchema``, ``uriTemplate``, ``mimeType``)
are produced by that bridge, not by these models: on the wire we stay snake_case, consistent
with the envelope.
"""

import logging
import re
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from ppma_contracts.base import (
    RESERVED_NAMESPACES,
    AppId,
    ContractModel,
    MessageType,
    NonEmptyStr,
    Probability,
    UtcDatetime,
)
from ppma_contracts.flow import Sensitivity

logger = logging.getLogger(__name__)
_EFFECT_VALUE = re.compile(r"[a-z][a-z_]*")

JsonSchema = dict[str, Any]
"""A JSON Schema document. In v0 it is validated only as a JSON object, not schema-checked."""


class ToolEffect(StrEnum):
    """Side effect of a tool; drives MCP annotations and auto-execute behavior (§5, §6)."""

    NONE = "none"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    EXTERNAL = "external"
    SEND = "send"
    """A message delivered to other people in the user's name: always asked (§6, PPMA#1033)."""

    @classmethod
    def _missing_(cls, value: object) -> "ToolEffect | None":
        """ADR-0024 fallback: an effect this reader does not know is read as ``send``, the
        strictest effect, so it is always asked and never more permissive than ``external``.

        Only a well-formed value (lowercase letters and ``_``) falls back, and it is logged; a
        wrong-case, empty or non-string value still fails validation (#1108 review F4).
        """
        if not isinstance(value, str) or _EFFECT_VALUE.fullmatch(value) is None:
            return None
        logger.warning("unknown tool effect %r read as 'send' (always asked)", value)
        return cls.SEND


_EFFECT_DEFAULT_THRESHOLD: dict[ToolEffect, float] = {
    ToolEffect.NONE: 0.0,
    ToolEffect.CREATE: 0.6,
    ToolEffect.UPDATE: 0.7,
    ToolEffect.DELETE: 0.85,
    ToolEffect.EXTERNAL: 0.85,
    ToolEffect.SEND: 0.85,
}
"""The threshold a tool gets when its manifest gives none (ADR-0045 point 1).

The numbers only seed the app's policy row; routing does not read them for ``none`` (always runs)
or ``send`` (always asked), so those two are listed for completeness, not as a decision.
"""


def effect_default_threshold(effect: ToolEffect, reversible: bool) -> float:
    """The execution-policy default for a tool of ``effect`` (ADR-0045 point 1)."""
    # `==` rather than `is`: a caller holding the wire-form string ("update" from a hand-built
    # manifest) must still get the irreversible default. An effect added to the enum later and
    # not to the table seeds the strictest number instead of raising (default-deny, like
    # `_THRESHOLD_ROUTED`); such an effect is always asked, so the number decides nothing.
    if effect == ToolEffect.UPDATE and not reversible:
        return 0.85
    return _EFFECT_DEFAULT_THRESHOLD.get(effect, 0.85)


def _seed_default_threshold(data: dict[str, Any]) -> float:
    """Compute a tool's threshold from its validated effect when the manifest gives none."""
    return effect_default_threshold(data["effect"], data["reversible"])


class EventTypeDecl(ContractModel):
    """An event type the app may emit."""

    type: MessageType
    description: NonEmptyStr
    payload_schema: JsonSchema
    sensitivity: Sensitivity | None = Field(
        default=None,
        description=(
            "Flow policy (ADR-0033): how sensitive this event's information is. Absent means "
            "unlabelled, which PPMA treats as health, financial and personal at once."
        ),
    )
    responds_to_ppma: bool = Field(
        default=True,
        description=(
            "False: an event of this type reports activity the app observes (the user's, other "
            "people's, bots'), never a response to something PPMA did, so PPMA never treats it "
            "as one it cannot place (ADR-0032 Amendment 3). Absent: it may be a response."
        ),
    )


class ToolHolding(StrEnum):
    """A tool's part in who holds a piece of work (ADR-0039 point 6)."""

    CLAIM = "claim"
    RELEASE = "release"


class ActsAs(StrEnum):
    """How PPMA's writes appear in the app (ADR-0039 point 7).

    ``user``: PPMA acts with the user's credential, so its changes look like the user's.
    ``own_account``: PPMA has its own identity in the app.
    """

    USER = "user"
    OWN_ACCOUNT = "own_account"


class ToolDecl(ContractModel):
    """A tool the app implements; its shape mirrors MCP's Tool.

    The MCP bridge derives tool annotations from ``effect`` and ``reversible``:
    ``readOnlyHint = (effect == none)``;
    ``destructiveHint = (effect == delete) or (effect == update and not reversible)``;
    ``openWorldHint = (effect in (external, send))``; ``idempotentHint`` is not derived.
    """

    name: MessageType = Field(description="Namespaced tool name; the command type.")
    description: NonEmptyStr = Field(description="Human-readable one-liner: what the tool does.")
    input_schema: JsonSchema = Field(
        description="JSON Schema of the tool's arguments (MCP inputSchema)."
    )
    output_schema: JsonSchema | None = Field(
        default=None, description="JSON Schema of the tool's result (MCP outputSchema)."
    )
    effect: ToolEffect = Field(
        description=(
            "PPMA extension: the tool's side effect. MCP bridge sets "
            "readOnlyHint = (effect == none); "
            "destructiveHint = (effect == delete) or (effect == update and not reversible); "
            "openWorldHint = (effect in (external, send)); idempotentHint is not derived. "
            "`send` (a message delivered to other people in the user's name) is always asked."
        )
    )
    reversible: bool = Field(
        description=(
            "PPMA extension: whether the effect can be cleanly undone. MCP bridge sets "
            "destructiveHint = (effect == delete) or (effect == update and not reversible); "
            "idempotentHint is not derived."
        )
    )
    requires_confirmation: bool = Field(
        default=False,
        description=(
            "PPMA extension: hard floor — the app always asks, regardless of confidence or "
            "threshold (docs/contract.md §6)."
        ),
    )
    default_threshold: Probability = Field(
        default_factory=_seed_default_threshold,
        description=(
            "PPMA extension: seeds the app's execution-policy table for this tool; auto-execute "
            "iff confidence >= threshold (docs/contract.md §6). Omitted: the effect's default "
            "(create 0.6; reversible update 0.7; irreversible update, delete and external 0.85; "
            "none 0.0; send 0.85, though a send is always asked)."
        ),
    )

    holding: ToolHolding | None = Field(
        default=None,
        description=(
            "PPMA extension: ``claim`` takes a piece of work for PPMA, ``release`` gives it up "
            "(ADR-0039 point 6). The app settles a race and answers ``rejected`` when the claim "
            "lost; its args name the work's URI."
        ),
    )

    @model_validator(mode="after")
    def _holding_tools_have_an_effect(self) -> Self:
        if self.holding is not None and self.effect == ToolEffect.NONE:
            raise ValueError("a claim or release tool changes the app: effect must not be 'none'")
        return self

    @model_validator(mode="after")
    def _effect_none_is_never_confirmed(self) -> Self:
        if self.effect == ToolEffect.NONE and self.requires_confirmation:
            raise ValueError(
                "effect 'none' tools (e.g. resources.read) are always auto-executed: "
                "requires_confirmation must be False (docs/contract.md §6)"
            )
        return self


class ResourceDecl(ContractModel):
    """A resource the app owns, addressed by ``{app}://`` URI (MCP Resource-template shape)."""

    uri_template: NonEmptyStr
    name: NonEmptyStr
    description: NonEmptyStr
    mime_type: str | None = None


def _duplicates(values: list[str]) -> list[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    return sorted(duplicates)


class AppManifest(ContractModel):
    """An app's events, tools, resources and policy defaults (docs/contract.md §5)."""

    app: AppId
    version: NonEmptyStr
    display_name: NonEmptyStr
    emits: tuple[EventTypeDecl, ...] = ()
    tools: tuple[ToolDecl, ...] = ()
    resources: tuple[ResourceDecl, ...] = ()
    ui_commands: tuple[MessageType, ...] | None = Field(
        default=None,
        description=(
            "The standard `ui.*` commands this app shows its user (e.g. `ui.notify`). Absent: "
            "every standard `ui.*` command. PPMA sends an app no `ui.*` it does not list."
        ),
    )
    acts_as: ActsAs = Field(
        default=ActsAs.USER,
        description="How PPMA's writes appear in the app (ADR-0039 point 7).",
    )

    @model_validator(mode="after")
    def _validate_manifest(self) -> Self:
        if self.app in RESERVED_NAMESPACES:
            raise ValueError(f"app '{self.app}' is a reserved namespace")
        for event in self.emits:
            if not event.type.startswith(f"{self.app}."):
                raise ValueError(f"event type '{event.type}' is outside app namespace '{self.app}'")
        for tool in self.tools:
            if not tool.name.startswith(f"{self.app}."):
                raise ValueError(f"tool '{tool.name}' is outside app namespace '{self.app}'")
        for resource in self.resources:
            if not resource.uri_template.startswith(f"{self.app}://"):
                raise ValueError(
                    f"resource '{resource.uri_template}' does not use scheme '{self.app}://'"
                )
        event_dups = _duplicates([event.type for event in self.emits])
        if event_dups:
            raise ValueError(f"duplicate event types: {', '.join(event_dups)}")
        tool_dups = _duplicates([tool.name for tool in self.tools])
        if tool_dups:
            raise ValueError(f"duplicate tools: {', '.join(tool_dups)}")
        resource_dups = _duplicates([resource.uri_template for resource in self.resources])
        if resource_dups:
            raise ValueError(f"duplicate resource uri_templates: {', '.join(resource_dups)}")
        for command in self.ui_commands or ():
            if not command.startswith("ui."):
                raise ValueError(f"ui command '{command}' is outside the 'ui' namespace")
        ui_dups = _duplicates(list(self.ui_commands or ()))
        if ui_dups:
            raise ValueError(f"duplicate ui commands: {', '.join(ui_dups)}")
        return self

    def takes_ui(self, type_: str) -> bool:
        """Whether this app shows the standard ``ui.*`` command ``type_`` (all, unless listed)."""
        return self.ui_commands is None or type_ in self.ui_commands

    def tool(self, name: str) -> ToolDecl | None:
        """Return the tool named ``name``, or ``None`` if this app does not declare it."""
        return next((tool for tool in self.tools if tool.name == name), None)


class ManifestReceipt(ContractModel):
    """Acknowledgement returned by ``PUT /v0/apps/{app}/manifest`` (docs/contract.md §8)."""

    app: AppId
    version: NonEmptyStr
    registered_at: UtcDatetime


class PolicyOrigin(StrEnum):
    """Who set a policy entry: the manifest, PPMA learning, or the user (docs/contract.md §6)."""

    DEFAULT = "default"
    LEARNED = "learned"
    USER = "user"


class PolicyEntry(ContractModel):
    """One row of an app's execution-policy table (docs/contract.md §6)."""

    tool: MessageType
    threshold: Probability
    always_ask: bool = False
    pinned: bool = False
    origin: PolicyOrigin = PolicyOrigin.DEFAULT

    @classmethod
    def from_tool(cls, tool: ToolDecl) -> Self:
        """Seed a policy entry from a tool's manifest defaults (origin=default)."""
        return cls(tool=tool.name, threshold=tool.default_threshold)


def should_auto_execute(confidence: float, entry: PolicyEntry, tool: ToolDecl) -> bool:
    """The app-side auto-execute rule (docs/contract.md §6).

    True iff the tool has ``effect: none`` (e.g. ``resources.read``), OR the command's confidence
    meets the tool's threshold and neither ``always_ask`` nor ``requires_confirmation`` apply.
    ``effect: send`` is a hard floor like ``requires_confirmation``: always asked, whatever the
    confidence or the entry, learned or pinned (PPMA#1033: PPMA never sends in the user's name
    without asking).
    """
    if tool.effect == ToolEffect.NONE:
        return True
    if tool.effect not in _THRESHOLD_ROUTED:  # default-deny: `send`, and any effect added later
        return False
    return confidence >= entry.threshold and not entry.always_ask and not tool.requires_confirmation


_THRESHOLD_ROUTED = frozenset(
    {ToolEffect.CREATE, ToolEffect.UPDATE, ToolEffect.DELETE, ToolEffect.EXTERNAL}
)
"""The effects confidence may auto-execute; every other effect but ``none`` is always asked."""


def apply_learned_threshold(entry: PolicyEntry, threshold: float, always_ask: bool) -> PolicyEntry:
    """Return the entry with PPMA's learned values, origin=learned.

    User-pinned entries are returned unchanged (AGENTS.md invariant 11: PPMA never overrides
    a pinned entry; the app also rejects ``policy.set_threshold`` for pinned entries).
    """
    if entry.pinned:
        return entry
    return PolicyEntry(
        tool=entry.tool,
        threshold=threshold,
        always_ask=always_ask,
        pinned=entry.pinned,
        origin=PolicyOrigin.LEARNED,
    )
