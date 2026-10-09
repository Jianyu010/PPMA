"""Decision explanations returned by ``explain`` (docs/contract.md §7, §8; ADR-0007).

Commands carry a one-line ``rationale`` and a ``decision_id`` on the wire; the full basis is
fetched on demand. Basis kinds are extensible, so ``kind`` stays a plain string with the
contract's constants below.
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


class Explanation(ContractModel):
    """Full basis of a decision, fetched via ``GET /decisions/{decision_id}/explain``."""

    decision_id: Ulid
    rationale: NonEmptyStr
    basis: list[BasisItem] = Field(min_length=1)
