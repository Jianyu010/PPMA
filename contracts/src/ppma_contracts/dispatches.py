"""Bounded dispatch status as seen by apps (docs/contract.md §8)."""

from enum import StrEnum

from pydantic import Field

from ppma_contracts.base import ContractModel, NonEmptyStr, Probability, UtcDatetime
from ppma_contracts.ids import Ulid


class DispatchStatus(StrEnum):
    """Lifecycle of a bounded dispatch launched by PPMA."""

    QUEUED = "queued"
    RUNNING = "running"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DispatchView(ContractModel):
    """A dispatch's status as exposed to apps (docs/contract.md §8)."""

    dispatch_id: Ulid = Field(description="ULID of the dispatch.")
    status: DispatchStatus = Field(description="Current lifecycle status.")
    title: NonEmptyStr = Field(description="Human-readable dispatch title.")
    created_at: UtcDatetime = Field(description="When the dispatch was created (UTC).")
    updated_at: UtcDatetime = Field(description="When the dispatch last changed status (UTC).")
    progress: Probability | None = Field(default=None, description="Progress in [0, 1].")
    summary: str | None = Field(default=None, description="One-line summary, once available.")
    decision_id: Ulid | None = Field(
        default=None, description="The decision that started the dispatch."
    )
    correlation_id: str | None = Field(
        default=None, description="Groups the dispatch with the chain that caused it."
    )


class DispatchList(ContractModel):
    """A listing of dispatches in a space (docs/contract.md §8)."""

    dispatches: list[DispatchView] = Field(default_factory=list)
