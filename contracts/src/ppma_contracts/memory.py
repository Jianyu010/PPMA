"""Memory view snapshots: Statement, MemoryView and their summaries (docs/contract.md §8).

A memory view is a rendered, user-facing snapshot of beliefs (``about_me``, ``project:{id}``).
Views are an extensible vocabulary, so ``view`` stays a plain string rather than an enum.
"""

import logging
import re
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, Probability, UtcDatetime

logger = logging.getLogger(__name__)
_ORIGIN_VALUE = re.compile(r"[a-z][a-z_]*")


class StatementOrigin(StrEnum):
    """Who asserted a memory statement (docs/contract.md §8).

    ``user`` is the user's own assertion; ``app`` is an app's authoritative record (a goal its
    owner app reports); ``inferred`` is PPMA's adopted belief from any other source.
    """

    USER = "user"
    APP = "app"
    INFERRED = "inferred"

    @classmethod
    def _missing_(cls, value: object) -> "StatementOrigin | None":
        """ADR-0024 fallback: an origin this reader does not know is read as ``inferred``,
        PPMA's adopted belief, never the user's or an app's own assertion (#1480).

        Only a well-formed value (lowercase letters and ``_``) falls back, and it is logged; a
        wrong-case, empty or non-string value still fails validation, as for ``ToolEffect``.
        """
        if not isinstance(value, str) or _ORIGIN_VALUE.fullmatch(value) is None:
            return None
        logger.warning("unknown statement origin %r read as 'inferred'", value)
        return cls.INFERRED


class Statement(ContractModel):
    """One belief inside a memory view."""

    id: str
    text: NonEmptyStr
    confidence: Probability
    origin: StatementOrigin
    editable: bool
    updated_at: UtcDatetime
    challenged_by: str | None = None
    """The id of the statement that prevails over this one (#1143): the user's correction of an
    app's record, or another app's newer record. The challenged record stays, as its app holds
    it; the reader shows the prevailing statement."""


class MemoryView(ContractModel):
    """A snapshot of a single memory view (docs/contract.md §8)."""

    view: NonEmptyStr
    version: int = Field(ge=0)
    statements: tuple[Statement, ...] = ()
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
