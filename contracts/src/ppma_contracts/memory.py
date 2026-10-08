"""Memory view snapshots: Statement, MemoryView and their summaries (docs/contract.md §8).

A memory view is a rendered, user-facing snapshot of beliefs (``about_me``, ``project:{id}``).
Views are an extensible vocabulary, so ``view`` stays a plain string rather than an enum.
"""

import re
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, Probability, UtcDatetime


class StatementOrigin(StrEnum):
    """Who asserted a memory statement: the user, or PPMA's inference (docs/contract.md §8)."""

    USER = "user"
    INFERRED = "inferred"


class Statement(ContractModel):
    """One belief inside a memory view."""

    id: str
    text: NonEmptyStr
    confidence: Probability
    origin: StatementOrigin
    editable: bool
    updated_at: UtcDatetime


class MemoryView(ContractModel):
    """A snapshot of a single memory view (docs/contract.md §8)."""

    view: NonEmptyStr
    version: int = Field(ge=0)
    statements: list[Statement] = Field(default_factory=list)
    updated_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _statement_ids_are_unique(self) -> Self:
        ids = [statement.id for statement in self.statements]
        if len(ids) != len(set(ids)):
            raise ValueError("statement ids must be unique within a view")
        return self


ABOUT_ME = "about_me"
"""View name of the user's self-profile."""

_PROJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def project_view(project_id: str) -> str:
    """Return the ``project:{id}`` view name for ``project_id``."""
    if _PROJECT_ID_PATTERN.fullmatch(project_id) is None:
        raise ValueError(
            f"invalid project_id {project_id!r}: must match {_PROJECT_ID_PATTERN.pattern}"
        )
    return f"project:{project_id}"


class MemoryViewSummary(ContractModel):
    """One entry of ``GET /memory/views`` (docs/contract.md §8)."""

    view: NonEmptyStr
    version: int = Field(ge=0)
    title: str | None = None


class MemoryViewList(ContractModel):
    """Response of ``GET /memory/views`` (docs/contract.md §8)."""

    views: list[MemoryViewSummary] = Field(default_factory=list)
