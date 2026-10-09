"""Bounded job status as seen by apps (docs/contract.md §8)."""

from enum import StrEnum

from pydantic import Field

from ppma_contracts.base import ContractModel, NonEmptyStr, Probability, UtcDatetime
from ppma_contracts.ids import Ulid


class JobStatus(StrEnum):
    """Lifecycle of a bounded job launched by PPMA."""

    QUEUED = "queued"
    RUNNING = "running"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobView(ContractModel):
    """A job's status as exposed to apps (docs/contract.md §8)."""

    job_id: Ulid = Field(description="ULID of the job.")
    status: JobStatus = Field(description="Current lifecycle status.")
    title: NonEmptyStr = Field(description="Human-readable job title.")
    created_at: UtcDatetime = Field(description="When the job was created (UTC).")
    updated_at: UtcDatetime = Field(description="When the job last changed status (UTC).")
    progress: Probability | None = Field(default=None, description="Progress in [0, 1].")
    summary: str | None = Field(default=None, description="One-line summary, once available.")
    decision_id: Ulid | None = Field(default=None, description="The decision that started the job.")
    correlation_id: str | None = Field(
        default=None, description="Groups the job with the chain that caused it."
    )


class JobList(ContractModel):
    """A listing of jobs in a space (docs/contract.md §8)."""

    jobs: list[JobView] = Field(default_factory=list)
