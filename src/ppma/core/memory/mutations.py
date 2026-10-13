"""Explicit-verb reducer handlers: reinforce, replace, promote, link, resolve, deactivate.

These apply a decomposition's named verb to a known item, still under the kernel's rules (pins,
authority, tiers, statistics). ``contradict`` and ``supersede`` are shared with ``memory.verbs``.
Only ``memory.reducer`` calls these.
"""

from ppma.core.memory.categories import CategoryRegistry
from ppma.core.memory.item import Link
from ppma.core.memory.operations import (
    Contradict,
    Deactivate,
    InvalidOperationError,
    LinkOp,
    Promote,
    Reinforce,
    Replace,
    Resolve,
    Supersede,
)
from ppma.core.memory.policies import SupportEstimator
from ppma.core.memory.support import (
    Hints,
    IdFactory,
    Outcome,
    Working,
    applied,
    attach,
    distinct_days,
    is_verified,
    promote_item,
    rejected,
    replica,
    surfaces,
    user_authority,
)
from ppma.core.memory.types import Lifecycle, LinkRelation, Tier
from ppma.core.memory.verbs import contradict, supersede


def reinforce(
    working: Working,
    op: Reinforce,
    index: int,
    categories: CategoryRegistry,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    item = working[op.item_id]
    spec = categories.get(item.category)
    obs = op.observation
    equivalent = item.claim.equivalent(obs.claim)
    if not (equivalent or spec.is_statistical(obs.origin)):
        raise InvalidOperationError("reinforce requires an equivalent claim or a statistic")
    rep = replica(obs, ids).model_copy(update={"supports": equivalent})
    updated = attach(item, rep, spec, est)
    working[item.item_id] = updated
    hints[item.item_id] = hints.get(item.item_id, False) or surfaces(obs)
    note = (
        "duplicate event" if updated is item else (None if equivalent else "statistical data point")
    )
    return [applied(index, "reinforce", "reinforce", (item.item_id,), note)], hints


def replace(
    working: Working,
    op: Replace,
    index: int,
    categories: CategoryRegistry,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    item = working[op.item_id]
    spec = categories.get(item.category)
    obs = op.observation
    if item.tier is Tier.LTM:
        raise InvalidOperationError("replace applies to STM items only (use supersede for LTM)")
    if (item.pinned and not user_authority(obs)) or not is_verified(spec, item, obs):
        return contradict(working, item, obs, spec, est, op, index, hints, ids)
    updated = attach(item.with_claim(obs.claim, obs.observed_at), replica(obs, ids), spec, est)
    working[item.item_id] = updated
    hints[item.item_id] = hints.get(item.item_id, False) or surfaces(obs)
    return [applied(index, "replace", "replace", (item.item_id,), None)], hints


def contradict_op(
    working: Working,
    op: Contradict,
    index: int,
    categories: CategoryRegistry,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    item = working[op.item_id]
    spec = categories.get(item.category)
    if item.claim.equivalent(op.observation.claim):
        return reinforce(working, _as_reinforce(op), index, categories, est, ids, hints)
    return contradict(working, item, op.observation, spec, est, op, index, hints, ids)


def _as_reinforce(op: Contradict) -> Reinforce:
    return Reinforce(item_id=op.item_id, observation=op.observation, provenance=op.provenance)


def promote(working: Working, op: Promote, index: int, categories: CategoryRegistry) -> Outcome:
    item = working[op.item_id]
    spec = categories.get(item.category)
    if item.pinned:
        return [rejected(index, op, "pinned item cannot be promoted")], {}
    if item.tier is Tier.LTM:
        return [rejected(index, op, "item is already LTM")], {}
    if not op.evidence:
        raise InvalidOperationError("promote needs recorded evidence")
    if not set(op.evidence) <= {r.replica_id for r in item.replicas}:
        raise InvalidOperationError("promotion evidence is not attached to the item")
    if not spec.promotion.qualifies(
        replicas=len(item.replicas),
        distinct_days=distinct_days(item.replicas),
        confidence=item.confidence,
    ):
        raise InvalidOperationError("promotion policy not met")
    authority = item.replicas[0].source.app if item.replicas else None
    working[item.item_id] = promote_item(item, spec, authority)
    return [applied(index, "promote", "promote", (item.item_id,), None)], {}


def supersede_op(
    working: Working,
    op: Supersede,
    index: int,
    categories: CategoryRegistry,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    item = working[op.item_id]
    spec = categories.get(item.category)
    obs = op.observation
    if (item.pinned and not user_authority(obs)) or not is_verified(spec, item, obs):
        return contradict(working, item, obs, spec, est, op, index, hints, ids)
    return supersede(working, item, obs, spec, est, op, index, hints, ids)


def link(working: Working, op: LinkOp, index: int) -> Outcome:
    item = working[op.item_id]
    target = working[op.target_id]
    working[item.item_id] = item.with_link(Link(relation=op.relation, target_id=op.target_id))
    if op.relation is LinkRelation.CONTRADICTS:
        working[target.item_id] = target.with_link(
            Link(relation=LinkRelation.CONTRADICTS, target_id=item.item_id)
        )
    return [applied(index, "link", "link", (item.item_id, op.target_id), None)], {}


def resolve(working: Working, op: Resolve, index: int) -> Outcome:
    item = working[op.item_id]
    if item.pinned:
        if not op.assertion:
            return [rejected(index, op, "a pinned item needs an explicit user revision")], {}
    elif not op.evidence:
        raise InvalidOperationError("resolve requires evidence")
    working[item.item_id] = item.transition(Lifecycle.RESOLVED)
    return [applied(index, "resolve", "resolve", (item.item_id,), op.reason)], {}


def deactivate(working: Working, op: Deactivate, index: int) -> Outcome:
    item = working[op.item_id]
    if item.pinned and not op.assertion:
        return [rejected(index, op, "a pinned item needs an explicit user revision")], {}
    working[item.item_id] = item.transition(Lifecycle.DEACTIVATED)
    return [applied(index, "deactivate", "deactivate", (item.item_id,), op.reason)], {}
