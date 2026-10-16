"""Decision explanations returned by ``explain`` (docs/contract.md §7, §8; ADR-0007).

Commands carry a one-line ``rationale`` and a ``decision_id`` on the wire; the full basis is
fetched on demand. Basis kinds are extensible, so ``kind`` stays a plain string with the
contract's constants below. ``summary`` and ``steps`` are the readable form (one paragraph and
one hop of provenance); both are optional so a consumer tolerates their absence.
"""

from pydantic import Field

from ppma_contracts.base import ContractModel, NonEmptyStr
from ppma_contracts.ids import Ulid

BASIS_EVENT = "event"
BASIS_STATEMENT = "statement"
BASIS_RESOURCE = "resource"
BASIS_DISPATCH = "dispatch"
BASIS_POLICY = "policy"
BASIS_MODEL = "model"


class BasisItem(ContractModel):
    """One piece of evidence behind a decision."""

    kind: NonEmptyStr
    ref: NonEmptyStr
    note: str | None = None


class ExplainStep(ContractModel):
    """One hop of a decision's provenance: what it is linked to, in one readable line."""

    kind: NonEmptyStr = Field(description="What the hop points at (``event``, ``entry``, …).")
    ref: NonEmptyStr = Field(description="Id of the thing pointed at.")
    summary: str = Field(description="One readable line about it.")


class Explanation(ContractModel):
    """Full basis of a decision, fetched via ``GET /decisions/{decision_id}/explain``."""

    decision_id: Ulid
    rationale: NonEmptyStr
    basis: list[BasisItem] = Field(min_length=1)
    summary: str | None = Field(
        default=None,
        description=(
            "One readable paragraph: what woke the decision, what it decided, what it relied "
            "on, what it issued. Absent when the backend has no readable form."
        ),
    )
    steps: list[ExplainStep] = Field(
        default_factory=list,
        description="One hop of the decision's provenance, in reading order; may be empty.",
    )
