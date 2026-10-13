"""The memory reducer entry point: apply operations purely and atomically.

``apply_operations`` is the single place that turns proposed verbs into new items. The batch is
applied to a private working copy, and each referencing operation is validated against that copy
as it stands when the operation runs (so a ``Resolve`` after a ``Supersede`` of the same item in
one batch is refused). Any raise discards the copy, so an invalid batch changes nothing.
"""

from collections.abc import Sequence

from ppma.core.memory import mutations, verbs
from ppma.core.memory.categories import DEFAULT_REGISTRY, CategoryRegistry
from ppma.core.memory.item import MemoryItem
from ppma.core.memory.operations import (
    Contradict,
    Deactivate,
    InactiveItemError,
    InvalidOperationError,
    LinkOp,
    MemoryOperation,
    Observe,
    Promote,
    Reinforce,
    Replace,
    Resolve,
    Supersede,
    UnknownItemError,
)
from ppma.core.memory.policies import DEFAULT_ESTIMATOR, SupportEstimator
from ppma.core.memory.support import (
    DEFAULT_IDS,
    AppliedOperation,
    IdFactory,
    ReductionResult,
    ViewDelta,
)
from ppma.core.memory.types import Lifecycle, LinkRelation

__all__ = ["AppliedOperation", "ReductionResult", "ViewDelta", "apply_operations"]

_REFERENCING = (Reinforce, Replace, Contradict, Promote, Supersede, LinkOp, Resolve, Deactivate)


def apply_operations(
    items: Sequence[MemoryItem],
    operations: Sequence[MemoryOperation],
    *,
    categories: CategoryRegistry = DEFAULT_REGISTRY,
    estimator: SupportEstimator = DEFAULT_ESTIMATOR,
    ids: IdFactory = DEFAULT_IDS,
) -> ReductionResult:
    """Apply ``operations`` to ``items``; return new items, history and view deltas.

    A category the registry does not know raises ``UnknownCategoryError``; an unknown or inactive
    reference raises ``UnknownItemError`` / ``InactiveItemError``; a structurally invalid verb
    raises ``InvalidOperationError``. Every raise is atomic: no operation is applied.
    """
    working: dict[str, MemoryItem] = {item.item_id: item for item in items}
    initial = dict(working)
    applied: list[AppliedOperation] = []
    hints: dict[str, bool] = {}
    for index, operation in enumerate(operations):
        _validate(working, operation)
        entries, new_hints = _dispatch(working, operation, index, categories, estimator, ids, hints)
        applied.extend(entries)
        hints.update(new_hints)

    return ReductionResult(
        items=tuple(working.values()),
        applied=tuple(applied),
        view_deltas=_view_deltas(initial, working, hints),
    )


def _validate(working: dict[str, MemoryItem], operation: MemoryOperation) -> None:
    """Check ``operation``'s references against the working state the batch has reached."""
    if isinstance(operation, Observe):
        return
    if not isinstance(operation, _REFERENCING):
        raise InvalidOperationError(f"unsupported operation: {operation!r}")
    targets = [operation.item_id]
    if isinstance(operation, LinkOp):
        targets.append(operation.target_id)
    for target in targets:
        item = working.get(target)
        if item is None:
            raise UnknownItemError(f"unknown item: {target!r}")
        if not item.active:
            raise InactiveItemError(f"item is not active: {target!r}")


def _dispatch(
    working: dict[str, MemoryItem],
    operation: MemoryOperation,
    index: int,
    categories: CategoryRegistry,
    estimator: SupportEstimator,
    ids: IdFactory,
    hints: dict[str, bool],
) -> tuple[list[AppliedOperation], dict[str, bool]]:
    if isinstance(operation, Observe):
        return verbs.observe(working, operation, index, categories, estimator, ids, hints)
    if isinstance(operation, Reinforce):
        return mutations.reinforce(working, operation, index, categories, estimator, ids, hints)
    if isinstance(operation, Replace):
        return mutations.replace(working, operation, index, categories, estimator, ids, hints)
    if isinstance(operation, Contradict):
        return mutations.contradict_op(working, operation, index, categories, estimator, ids, hints)
    if isinstance(operation, Promote):
        return mutations.promote(working, operation, index, categories)
    if isinstance(operation, Supersede):
        return mutations.supersede_op(working, operation, index, categories, estimator, ids, hints)
    if isinstance(operation, LinkOp):
        return mutations.link(working, operation, index)
    if isinstance(operation, Resolve):
        return mutations.resolve(working, operation, index)
    return mutations.deactivate(working, operation, index)


def _view_deltas(
    initial: dict[str, MemoryItem], working: dict[str, MemoryItem], hints: dict[str, bool]
) -> tuple[ViewDelta, ...]:
    deltas: list[ViewDelta] = []
    for item in working.values():
        before = initial.get(item.item_id)
        if before is None:
            op = "added"
        elif item.lifecycle is not Lifecycle.ACTIVE and before.lifecycle is Lifecycle.ACTIVE:
            op = "retired"
        elif item != before:
            op = "updated"
        else:
            continue
        targets = tuple(
            link.target_id
            for link in item.links
            if link.target_id in working and working[link.target_id].active
        )
        deltas.append(
            ViewDelta(
                item_id=item.item_id,
                category=item.category,
                identity_key=item.identity_key,
                op=op,
                text=item.claim.text,
                confidence=item.confidence,
                origin=item.origin,
                pinned=item.pinned,
                tier=item.tier,
                contested=any(link.relation is LinkRelation.CONTRADICTS for link in item.links),
                always_surface=hints.get(item.item_id, False),
                goal_linked=any(working[t].category == "goal" for t in targets),
                links=targets,
                superseded_by=item.superseded_by,
            )
        )
    return tuple(deltas)
