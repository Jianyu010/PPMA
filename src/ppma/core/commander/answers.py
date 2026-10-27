"""Answer models of the Commander's asks: ``command.decide`` (prompts doc §5) and
``command.exit_check`` (§6).

Tolerant readers of what a model answers: unknown fields are ignored, optional fields default,
and a time the model wrote in a shape ``datetime.fromisoformat`` cannot read becomes ``None``
(the Core then fills a deadline, or drops the step that needed the time, instead of discarding
the whole answer). The schema the model sees is ``model_json_schema()`` of these models, so the
field names are the prompts doc's; ``StepModel.from_`` is aliased to ``from``.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)


def _lenient_time(value: Any) -> Any:
    """A time as the model wrote it: ISO 8601 text or nothing; unreadable text reads as None."""
    if value is None or isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() in {"null", "none"}:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _difficulty(value: Any) -> Any:
    """A dispatch's difficulty as the model wrote it; anything unreadable is ``medium`` (#855)."""
    return value if value in ("easy", "medium", "hard") else "medium"


type LenientTime = Annotated[
    datetime | None, BeforeValidator(_lenient_time), AfterValidator(_as_utc)
]
"""An optional time in an answer: aware UTC when readable, ``None`` otherwise."""


class _Tolerant(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class CommandAnswer(_Tolerant):
    """One command the model wants issued (§5 ``commands[]``)."""

    target: str
    type: str
    args: dict[str, Any] = Field(default_factory=dict)
    about: list[str] = Field(default_factory=list)
    premises: list[str] = Field(default_factory=list)
    """Entry or open-work ids that must hold for the effect to be right (#262)."""
    confidence: float = 0.5
    reason: str = ""
    expires_at: LenientTime = None


class DispatchAnswer(_Tolerant):
    """The mission the model wants dispatched (§5 ``dispatch``)."""

    watch: dict[str, Any] | None = None
    goal: str
    context: str = ""
    tools: list[str] = Field(default_factory=list)
    about: list[str] = Field(default_factory=list)
    completion_criteria: list[str] = Field(default_factory=list)
    """What a finished mission must show (spec §8.6): instructions to the model, never a check
    the Core runs on its answer."""
    stop_conditions: list[str] = Field(default_factory=list)
    """When the mission should stop trying (spec §8.6): advisory text for the model. The
    deadline and budget are the only stop controls PPMA enforces (#763)."""
    deadline: LenientTime = None
    difficulty: Annotated[
        Literal["easy", "medium", "hard"],
        BeforeValidator(_difficulty),
        # The adapter's schema check runs before the model, so an unknown string must pass it
        # the way an unreadable time does, and reach the validator that reads it as medium.
        WithJsonSchema({"anyOf": [{"enum": ["easy", "medium", "hard"]}, {"type": "string"}]}),
    ] = "medium"
    """How hard the work is for an agent (#855): the Core judges this, never an engine."""


class StepCommandModel(_Tolerant):
    """The pre-approved command of an effect step."""

    target: str
    type: str
    args: dict[str, Any] = Field(default_factory=dict)


class StepModel(_Tolerant):
    """One plan step as answered (spec §8.5): one-shot ``at`` or recurring ``every``/``from``/
    ``until``; an effect step carries ``command``, a review step ``question``."""

    step_id: str
    kind: Literal["effect", "review"]
    at: LenientTime = None
    every: str | None = None
    from_: LenientTime = Field(default=None, alias="from")
    until: LenientTime = None
    command: StepCommandModel | None = None
    question: str | None = None


class PlanOpAnswer(_Tolerant):
    """One plan operation (§5 ``plans[]``)."""

    op: Literal["install", "amend", "stop"]
    plan_id: str = ""
    about: list[str] = Field(default_factory=list)
    ends: LenientTime = None
    steps: list[StepModel] = Field(default_factory=list)


def _count(value: Any) -> Any:
    """A count as the model wrote it; anything unreadable is 0."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


class FilterOpAnswer(_Tolerant):
    """One intake filter operation (ADR-0042, §5 ``filters[]``)."""

    op: Literal["install", "lift"]
    filter_id: str = ""
    match: str = ""
    except_: list[str] = Field(default_factory=list, alias="except")
    reason: str = ""
    about: list[str] = Field(default_factory=list)
    reread: Annotated[
        int,
        BeforeValidator(_count),
        WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "string"}]}),
    ] = 0
    requested: bool = False
    """The user asked for this filter in the request or answer that woke the Commander (#1116)."""


class MissionOpAnswer(_Tolerant):
    """A lifecycle proposal; Core resolves task authority from the committed view."""

    op: str = ""
    task_id: str = ""
    until: LenientTime = None
    review_at: LenientTime = None
    reason: str = ""


class CommanderAnswer(_Tolerant):
    """The whole ``command.decide`` answer (prompts doc §5)."""

    review: str = ""
    commands: list[CommandAnswer] = Field(default_factory=list)
    dispatch: DispatchAnswer | None = None
    plans: list[PlanOpAnswer] = Field(default_factory=list)
    filters: list[FilterOpAnswer] = Field(default_factory=list)
    missions: list[MissionOpAnswer] = Field(default_factory=list)
    unmet: list[str] = Field(default_factory=list)
    silence: str | None = None


class ExitAnswer(_Tolerant):
    """The ``command.exit_check`` answer (prompts doc §6)."""

    verdict: Literal["keep", "act", "let_go"]
    until: LenientTime = None
    reason: str = ""
