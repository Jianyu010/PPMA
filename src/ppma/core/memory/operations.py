"""The nine fixed lifecycle verbs as typed proposals (ADR-0016 §4, ADR-0017 §3b).

Every memory change is one of these verbs, carries provenance, and is applied only by
``memory.reducer.apply_operations`` before reaching ``epistemic.commit``. ``Observe`` is the
decomposition's main socket and applies the whole contradiction rule; the explicit verbs are still
subject to the same enforcement (authority, pins, tier, statistics).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.memory.observation import Observation
from ppma.core.memory.types import LinkRelation, Provenance


class MemoryKernelError(Exception):
    """Base class for invalid batches; a raise means nothing was applied (atomic)."""


class UnknownCategoryError(MemoryKernelError):
    """An observation or operation named a category the registry does not know."""


class UnknownItemError(MemoryKernelError):
    """An operation referenced an item id that does not exist."""


class InactiveItemError(MemoryKernelError):
    """An explicit verb targeted a superseded, resolved or deactivated item."""


class InvalidOperationError(MemoryKernelError):
    """An operation is structurally invalid for the target (e.g. ``replace`` on LTM)."""


class _Operation(BaseModel):
    model_config = ConfigDict(frozen=True)

    provenance: Provenance


class Observe(_Operation):
    """Admit a new observation; create an item or apply the support/conflict rule."""

    op: Literal["observe"] = "observe"
    observation: Observation


class Reinforce(_Operation):
    """Add supporting evidence to an existing item."""

    op: Literal["reinforce"] = "reinforce"
    item_id: str
    observation: Observation


class Replace(_Operation):
    """Overwrite an STM claim in place with a newer value (ADR-0016 §3)."""

    op: Literal["replace"] = "replace"
    item_id: str
    observation: Observation


class Contradict(_Operation):
    """Keep a conflicting value as a separate item linked ``contradicts``."""

    op: Literal["contradict"] = "contradict"
    item_id: str
    observation: Observation


class Promote(_Operation):
    """Consolidate an STM item into LTM with recorded evidence (ADR-0016 §5)."""

    op: Literal["promote"] = "promote"
    item_id: str
    evidence: tuple[str, ...]


class Supersede(_Operation):
    """Replace an item with a new one, keeping the old in history (ADR-0016 §3)."""

    op: Literal["supersede"] = "supersede"
    item_id: str
    observation: Observation


class LinkOp(_Operation):
    """Add a typed relation to another item; ``contradicts`` is recorded both ways."""

    op: Literal["link"] = "link"
    item_id: str
    relation: LinkRelation
    target_id: str


class Resolve(_Operation):
    """Mark an item resolved with evidence; ``assertion`` allows an explicit user revision."""

    op: Literal["resolve"] = "resolve"
    item_id: str
    reason: str
    evidence: tuple[str, ...] = ()
    assertion: bool = False


class Deactivate(_Operation):
    """Forget an item (TTL decay or user revision); ``assertion`` allows a pinned revision."""

    op: Literal["deactivate"] = "deactivate"
    item_id: str
    reason: str
    assertion: bool = False


MemoryOperation = Annotated[
    Observe
    | Reinforce
    | Replace
    | Contradict
    | Promote
    | Supersede
    | LinkOp
    | Resolve
    | Deactivate,
    Field(discriminator="op"),
]
"""A proposed memory operation; one of the nine fixed verbs."""
