"""Typed model-boundary proposals for intake and surface action phases."""

from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ppma.core.memory.operations import MemoryOperation


class AttentionProposal(BaseModel):
    """A model-proposed attention adjustment, bound to the actual intake event."""

    importance: float = Field(ge=0, le=1)
    hold_until: AwareDatetime | None = None


class IntakePlan(BaseModel):
    """Interpretation proposals; provenance is rebound to the actual ledger event."""

    model_config = ConfigDict(extra="forbid")
    operations: list[MemoryOperation] = Field(default_factory=list)
    rationale: str = "Intake accepted"
    attention: AttentionProposal | None = None
    review_hubs: list[str] = Field(default_factory=list)


class EventIntakePlan(IntakePlan):
    """One event's intake plan inside a batch answer; ``event_id`` binds it to its ledger event."""

    event_id: str


class BatchIntakePlan(BaseModel):
    """One ``memory.interpret`` answer covering every event of a sequencer batch (PPMA#168)."""

    model_config = ConfigDict(extra="forbid")
    plans: list[EventIntakePlan] = Field(default_factory=list)


class ToolCandidate(BaseModel):
    """One proposed effect; correctness is decided separately from belief support."""

    model_config = ConfigDict(extra="forbid")
    target: str
    type: str
    args: dict[str, Any] = Field(default_factory=dict)
    rationale: str
    expires_at: AwareDatetime | None = None
    hub_id: str | None = None
    effect_key: str | None = None
    sources: list[str] = Field(default_factory=list)
    """Ids of the memory items the proposal relied on (PPMA#115); recorded as ``memory`` refs."""


class ContextCandidate(BaseModel):
    """Read-only dispatch context supplied by the action proposal."""

    ref: str
    content: str


class DispatchCandidate(BaseModel):
    """A bounded dispatch proposal; the harness still has no commit authority."""

    title: str
    goal: str
    completion_criteria: list[str]
    context: list[ContextCandidate] = Field(default_factory=list)
    tool_scope: list[str] = Field(default_factory=list)
    authorized_scope: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The effects the dispatch may propose, when it proposes any: `max_commands` "
            "(int >= 1), optional `unique_paths` (dotted paths), and `rules` (a list of "
            "`{path, equals}`, `{path, one_of: [...]}`, `{path, contains: [...]}` or the "
            "correlated `{path, by, text, contains: {key: [tokens]}}`), plus optional "
            "informational keys. Paths are dotted with `*` over lists, e.g. "
            "`commands.*.args.to`."
        ),
    )
    stop_conditions: list[str] = Field(default_factory=list)
    deadline: AwareDatetime | None = None
    return_to: str
    effect_key: str | None = None
    max_wall_seconds: int = Field(default=300, gt=0, le=3600)
    hub_id: str | None = None
    sources: list[str] = Field(default_factory=list)
    """Ids of the memory items the dispatch relied on (PPMA#115); recorded as ``memory`` refs."""


class TimerCandidate(BaseModel):
    """Schedule a future surface action; effects still require a fresh action decision."""

    timer_id: str
    due_at: AwareDatetime
    hub_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class ActionPlan(BaseModel):
    """Effects proposed from the committed surface, never during event intake."""

    model_config = ConfigDict(extra="forbid")
    commands: list[ToolCandidate] = Field(default_factory=list)
    dispatch: DispatchCandidate | None = None
    rationale: str = "Surface reviewed"
    timers: list[TimerCandidate] = Field(default_factory=list)
