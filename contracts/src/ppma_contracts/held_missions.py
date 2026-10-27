"""Missions the Core has decided but holds for its own decision's answers (docs/contract.md §8).

A mission decided together with a query or a ``ui.ask`` does not start before the answer it may
need (#252): the Core commits the decision and the asks, and the mission waits. ``GET
/v0/spaces/{space}/held-missions`` is the owner's read of those missions until the answer's wake
dispatches them — never raw ids in the rendered fields. Every field is optional with a default,
so the shape stays additive for a tolerant reader.
"""

from pydantic import Field

from ppma_contracts.base import ContractModel, UtcDatetime


class HeldMissionWaiting(ContractModel):
    """One open piece of work the held mission waits on, as the owner reads it."""

    id: str = Field(default="", description="The open work record's id.")
    what: str = Field(
        default="",
        description="The question asked, or the read whose answer the mission waits for.",
    )
    answerable: bool = Field(
        default=False,
        description=(
            "Whether the owner can answer this item: a question they were asked, rather than a "
            "read PPMA itself is waiting on (#839 F2)."
        ),
    )


class HeldMissionView(ContractModel):
    """A decided mission held for its decision's answers (docs/contract.md §8)."""

    decision_id: str = Field(default="", description="The decision that decided and held it.")
    title: str = Field(default="", description="Human title from the mission's goal.")
    about: list[str] = Field(
        default_factory=list, description="The about entries' texts (never raw ids)."
    )
    waiting_on: list[HeldMissionWaiting] = Field(
        default_factory=list, description="The open work whose answers release the mission."
    )
    created_at: UtcDatetime | None = Field(
        default=None, description="When the Core decided and held the mission (UTC)."
    )


class HeldMissionsResponse(ContractModel):
    """A listing of a space's held missions (docs/contract.md §8)."""

    space: str = Field(default="", description="The space the held missions belong to.")
    items: list[HeldMissionView] = Field(default_factory=list)
