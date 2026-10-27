"""The mission answer contract: the shared shape of one ``mission.run`` answer (ADR-0028).

A mission answers one dispatch in JSON. The shape is part of the shared port contract, not an
adapter's private choice: the Core supplies it on the ``DispatchEnvelope`` (``answer_schema``,
ADR-0028 decision 4, #763) and every harness renders and validates the same answer. The shape
only says what the answer carries; whether the answer is honest, in bounds and within trust stays
HyperAgent's and the Core's business (ADR-0028).

``MissionAnswer`` is the answer every harness takes. ``WorkspaceMissionAnswer`` adds the files a
tool-using workspace mission produced (``WorkspaceHarness``, #164): a capability of that harness,
not of the task, so the Core's base shape does not carry it.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator


class ProposedCommand(BaseModel):
    """A command the mission proposes; PPMA's Commander decides whether it issues."""

    model_config = ConfigDict(extra="ignore")

    target: str
    type: str
    args: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class ProposedPlan(BaseModel):
    """A plan the mission proposes (steps in the Commander's step format)."""

    model_config = ConfigDict(extra="ignore")

    ends: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)


class Proposed(BaseModel):
    """What the mission proposes PPMA should do."""

    model_config = ConfigDict(extra="ignore")

    commands: list[ProposedCommand] = Field(default_factory=list)
    plan: ProposedPlan | None = None


def _loose_flag() -> dict[str, Any]:
    """``handoff_applied``'s advertised schema: a judged flag the model may write as text."""
    return {
        "anyOf": [{"type": "boolean"}, {"type": "null"}, {"type": "string"}],
        "description": "true, false or null",
    }


_LOOSE_FLAG = _loose_flag()
"""The one advertised schema; kept as a value so every build of the model schema agrees."""


class MissionAnswer(BaseModel):
    """The answer shape of ``mission.run`` (prompts doc §8)."""

    model_config = ConfigDict(extra="ignore")

    outcome: Literal["completed", "failed", "stopped"]
    report: str = ""
    evidence: list[str] = Field(default_factory=list)
    proposed: Proposed = Field(default_factory=Proposed)
    report_for_worker: str | None = None
    handoff_note: str | None = None
    handoff_applied: Annotated[bool | None, WithJsonSchema(_LOOSE_FLAG)] = None

    # The Worker fields never fail an answer: an unreadable value reads as not given (#914 F1).
    # The schema the agent checks against takes a string for the flag too ("null", "unknown").
    @field_validator("report_for_worker", "handoff_note", mode="before")
    @classmethod
    def _text_or_none(cls, value: Any) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("handoff_applied", mode="before")
    @classmethod
    def _flag_or_none(cls, value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return {"true": True, "false": False}.get(value.strip().lower())
        return None


class ProducedFile(BaseModel):
    """A file the mission wrote in its workspace."""

    model_config = ConfigDict(extra="ignore")

    path: str
    description: str = ""


class WorkspaceMissionAnswer(MissionAnswer):
    """``mission.run``'s answer with the files a workspace mission produced."""

    artifacts: list[ProducedFile] = Field(default_factory=list)
