"""Surface boundary models: the surface operations, changes and reduction result (ADR-0018).

Pure models; the reducer that applies them lives in ``memory.surface``.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.memory.hub import Hub, HubItemRole, HubStatus, TimerIntent
from ppma.core.memory.support import ViewDelta
from ppma.core.memory.types import AwareUtc


class _SurfaceOp(BaseModel):
    model_config = ConfigDict(frozen=True)


class Spawn(_SurfaceOp):
    """Open a new hub for a surfacing item."""

    kind: Literal["spawn"] = "spawn"
    hub_id: str
    item_id: str
    summary: str
    i0: float = 0.0
    role: HubItemRole = HubItemRole.SUBJECT
    identity_key: str | None = None


class Attach(_SurfaceOp):
    """Attach an active item to an existing hub."""

    kind: Literal["attach"] = "attach"
    hub_id: str
    item_id: str
    role: HubItemRole = HubItemRole.SUBJECT
    identity_key: str | None = None


class Detach(_SurfaceOp):
    """Detach a resolved/deactivated/superseded item from a hub."""

    kind: Literal["detach"] = "detach"
    hub_id: str
    item_id: str


class Bump(_SurfaceOp):
    """Raise a hub's importance for new relevant evidence or an ignored ask."""

    kind: Literal["bump"] = "bump"
    hub_id: str
    delta: float
    at: AwareUtc


class ResolveHub(_SurfaceOp):
    """Retire an idle hub (no active pointers, no pending work)."""

    kind: Literal["resolve"] = "resolve"
    hub_id: str
    reason: str


class SetStatus(_SurfaceOp):
    """Change a hub's status without touching its items (e.g. attention retirement)."""

    kind: Literal["set_status"] = "set_status"
    hub_id: str
    status: HubStatus


class OpenCommand(_SurfaceOp):
    """Track an issued command on a hub."""

    kind: Literal["open_command"] = "open_command"
    hub_id: str
    command_id: str


class CloseCommand(_SurfaceOp):
    """Close a settled command on a hub."""

    kind: Literal["close_command"] = "close_command"
    hub_id: str
    command_id: str
    status: str


class LinkDispatch(_SurfaceOp):
    """Track a dispatch on a hub."""

    kind: Literal["link_dispatch"] = "link_dispatch"
    hub_id: str
    dispatch_id: str


class DispatchSettled(_SurfaceOp):
    """Close a completed dispatch on a hub."""

    kind: Literal["dispatch_settled"] = "dispatch_settled"
    hub_id: str
    dispatch_id: str


class Merge(_SurfaceOp):
    """Merge two hubs; declared for completeness, emitted by later maintainer policies."""

    kind: Literal["merge"] = "merge"
    hub_id: str
    other_hub_id: str


class Split(_SurfaceOp):
    """Split a hub; declared for completeness, emitted by later maintainer policies."""

    kind: Literal["split"] = "split"
    hub_id: str
    new_hub_id: str
    item_ids: tuple[str, ...]


SurfaceOperation = Annotated[
    Spawn
    | Attach
    | Detach
    | Bump
    | ResolveHub
    | SetStatus
    | OpenCommand
    | CloseCommand
    | LinkDispatch
    | DispatchSettled
    | Merge
    | Split,
    Field(discriminator="kind"),
]
"""A surface operation: the proposed/applied surface diff."""


class _SurfaceChange(BaseModel):
    model_config = ConfigDict(frozen=True)


class ItemDeltaChange(_SurfaceChange):
    """A memory change from the reducer; the surface's main input."""

    kind: Literal["item"] = "item"
    delta: ViewDelta


class CommandOpened(_SurfaceChange):
    kind: Literal["command_opened"] = "command_opened"
    command_id: str
    hub_id: str


class CommandSettled(_SurfaceChange):
    kind: Literal["command_settled"] = "command_settled"
    command_id: str
    status: str


class DispatchOpened(_SurfaceChange):
    kind: Literal["dispatch_opened"] = "dispatch_opened"
    dispatch_id: str
    hub_id: str


class DispatchSettledChange(_SurfaceChange):
    kind: Literal["dispatch_settled"] = "dispatch_settled"
    dispatch_id: str


class AttentionSignal(_SurfaceChange):
    """An ask outcome that feeds attention (ADR-0018 §8); app silence does not."""

    kind: Literal["attention_signal"] = "attention_signal"
    command_id: str
    effect: Literal["ignored", "dismissed", "no_outcome"]
    hub_id: str | None = None
    """The command's recorded hub, used when PPMA's own expiry already unlinked the command."""


class AttentionTick(_SurfaceChange):
    """Recompute attention at ``at``; retire attention but never resolve memory."""

    kind: Literal["attention_tick"] = "attention_tick"


SurfaceChange = Annotated[
    ItemDeltaChange
    | CommandOpened
    | CommandSettled
    | DispatchOpened
    | DispatchSettledChange
    | AttentionSignal
    | AttentionTick,
    Field(discriminator="kind"),
]
"""An input to the surface reducer: a memory change or lifecycle bookkeeping."""


class SurfaceReduction(BaseModel):
    """New hubs, the applied surface diff and the timer intents to schedule."""

    model_config = ConfigDict(frozen=True)

    hubs: tuple[Hub, ...]
    operations: tuple[SurfaceOperation, ...]
    timer_intents: tuple[TimerIntent, ...]
