"""Plans PPMA has installed in a space (docs/contract.md §8).

A plan is the Commander's scheduled work: effect steps that run on their own, review steps that
wake the Commander. ``GET /v0/spaces/{space}/plans`` is the owner's read of them, rendered for
the user: a human title derived from the plan's ``about`` entries and its next step, never raw
ids. Every field is optional with a default, so the shape stays additive for a tolerant reader.
"""

from enum import StrEnum

from pydantic import Field

from ppma_contracts.base import ContractModel, UtcDatetime


class PlanStatus(StrEnum):
    """Lifecycle of a plan: active while its steps may run, else stopped or ended."""

    ACTIVE = "active"
    STOPPED = "stopped"
    ENDED = "ended"


class PlanNextStep(ContractModel):
    """The earliest upcoming step of a plan, as the user reads it."""

    at: UtcDatetime | None = Field(default=None, description="When the step is next due (UTC).")
    what: str = Field(default="", description="Human-readable step: the question, or the effect.")


class PlanView(ContractModel):
    """A plan as exposed to the owner (docs/contract.md §8)."""

    id: str = Field(default="", description="The plan's id.")
    version: int = Field(default=1, description="The plan's version; an amend bumps it.")
    status: PlanStatus = Field(default=PlanStatus.ACTIVE, description="Current lifecycle status.")
    title: str = Field(default="", description="Human title from the about entries and next step.")
    about: list[str] = Field(
        default_factory=list, description="The about entries' texts (never raw ids)."
    )
    ends: UtcDatetime | None = Field(default=None, description="When the plan ends (UTC).")
    next_step: PlanNextStep | None = Field(
        default=None, description="The earliest upcoming step, or null when none remains."
    )
    steps: int = Field(default=0, description="How many steps the plan holds.")
    updated_at: UtcDatetime | None = Field(
        default=None, description="When the plan last changed (UTC)."
    )


class PlansResponse(ContractModel):
    """A listing of a space's plans (docs/contract.md §8)."""

    space: str = Field(default="", description="The space the plans belong to.")
    items: list[PlanView] = Field(default_factory=list)
