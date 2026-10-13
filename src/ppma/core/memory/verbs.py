"""Observe-family reducer handlers: the contradiction rule at the heart of memory (ADR-0016 §3).

``observe`` admits one observation and derives the actual verb (create, reinforce, replace,
supersede or contradict); ``contradict`` and ``supersede`` are shared with the explicit verbs in
``memory.mutations``. Only ``memory.reducer`` calls these.
"""

from ppma.core.memory.categories import CategoryRegistry, CategorySpec
from ppma.core.memory.item import Link, MemoryItem, Replica
from ppma.core.memory.observation import Observation
from ppma.core.memory.operations import MemoryOperation, Observe
from ppma.core.memory.policies import SupportEstimator
from ppma.core.memory.support import (
    Hints,
    IdFactory,
    Outcome,
    Working,
    applied,
    attach,
    authority_trusted,
    is_verified,
    new_item,
    promote_item,
    replica,
    surfaces,
    user_authority,
)
from ppma.core.memory.types import Lifecycle, LinkRelation, Tier


def observe(
    working: Working,
    op: Observe,
    index: int,
    categories: CategoryRegistry,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    """Admit an observation: create, reinforce, replace, supersede or contradict per ADR-0016."""
    obs = op.observation
    spec = categories.get(obs.category)
    key = spec.identity_key(obs.claim)
    rep = replica(obs, ids)
    active = [
        it
        for it in working.values()
        if it.active and it.category == spec.name and it.identity_key == key
    ]

    if not active:
        return _create(working, op, obs, spec, rep, key, index, est, ids, hints)

    match = next((it for it in active if it.claim.equivalent(obs.claim)), None)
    if match is not None:
        updated = attach(match, rep, spec, est)
        working[match.item_id] = updated
        hints[match.item_id] = hints.get(match.item_id, False) or surfaces(obs)
        note = "duplicate event" if updated is match else None
        return [applied(index, "observe", "reinforce", (match.item_id,), note)], hints

    current = max(active, key=lambda it: it.last_reinforced_at)
    if current.pinned and not user_authority(obs):
        return contradict(working, current, obs, spec, est, op, index, hints, ids)
    if spec.is_statistical(obs.origin) and not user_authority(obs):
        contrary_rep = rep.model_copy(update={"supports": False})
        updated = attach(current, contrary_rep, spec, est)
        working[current.item_id] = updated
        hints[current.item_id] = hints.get(current.item_id, False) or surfaces(obs)
        return [
            applied(index, "observe", "observe", (current.item_id,), "statistical data point")
        ], hints
    if is_verified(spec, current, obs):
        if current.tier is Tier.STM:
            updated = attach(current.with_claim(obs.claim, obs.observed_at), rep, spec, est)
            working[current.item_id] = updated
            hints[current.item_id] = hints.get(current.item_id, False) or surfaces(obs)
            return [applied(index, "observe", "replace", (current.item_id,), None)], hints
        return supersede(working, current, obs, spec, est, op, index, hints, ids)
    return contradict(working, current, obs, spec, est, op, index, hints, ids)


def _create(
    working: Working,
    op: Observe,
    obs: Observation,
    spec: CategorySpec,
    rep: Replica,
    key: str,
    index: int,
    est: SupportEstimator,
    ids: IdFactory,
    hints: Hints,
) -> Outcome:
    if user_authority(obs) and spec.pinnable:
        item = new_item(
            spec,
            obs,
            rep,
            tier=Tier.LTM,
            pinned=True,
            conf=1.0,
            provenance=op.provenance,
            ids=ids,
        )
        working[item.item_id] = item
        hints[item.item_id] = surfaces(obs)
        return [applied(index, "observe", "observe", (item.item_id,), None)], hints

    item = new_item(
        spec,
        obs,
        rep,
        tier=Tier.STM,
        pinned=False,
        conf=est.confidence(supports=1, contrary=0),
        provenance=op.provenance,
        ids=ids,
    )
    working[item.item_id] = item
    entries = [applied(index, "observe", "observe", (item.item_id,), None)]
    for pred in [
        it
        for it in working.values()
        if not it.active
        and it.category == spec.name
        and it.identity_key == key
        and it.item_id != item.item_id
    ]:
        working[item.item_id] = working[item.item_id].with_link(
            Link(relation=LinkRelation.DERIVED_FROM, target_id=pred.item_id)
        )
    if spec.promotion.authority_promotes and authority_trusted(spec, obs):
        working[item.item_id] = promote_item(working[item.item_id], spec, obs.source.app)
        entries.append(applied(index, "observe", "promote", (item.item_id,), "authority-bound"))
    hints[item.item_id] = surfaces(obs)
    return entries, hints


def contradict(
    working: Working,
    current: MemoryItem,
    obs: Observation,
    spec: CategorySpec,
    est: SupportEstimator,
    op: MemoryOperation,
    index: int,
    hints: Hints,
    ids: IdFactory,
) -> Outcome:
    """Keep a conflicting value separate, linked ``contradicts`` both ways (ADR-0016 §3)."""
    rival = new_item(
        spec,
        obs,
        replica(obs, ids),
        tier=Tier.STM,
        pinned=False,
        conf=est.confidence(supports=1, contrary=0),
        provenance=op.provenance,
        ids=ids,
    )
    working[rival.item_id] = rival
    working[current.item_id] = current.with_link(
        Link(relation=LinkRelation.CONTRADICTS, target_id=rival.item_id)
    )
    working[rival.item_id] = working[rival.item_id].with_link(
        Link(relation=LinkRelation.CONTRADICTS, target_id=current.item_id)
    )
    hints[current.item_id] = hints.get(current.item_id, False) or surfaces(obs)
    hints[rival.item_id] = surfaces(obs)
    return [applied(index, op.op, "contradict", (current.item_id, rival.item_id))], hints


def supersede(
    working: Working,
    current: MemoryItem,
    obs: Observation,
    spec: CategorySpec,
    est: SupportEstimator,
    op: MemoryOperation,
    index: int,
    hints: Hints,
    ids: IdFactory,
) -> Outcome:
    """Replace the current value with a new active item, keeping the old in history."""
    pinned = user_authority(obs) and spec.pinnable
    successor = new_item(
        spec,
        obs,
        replica(obs, ids),
        tier=Tier.LTM,
        pinned=pinned,
        conf=1.0 if pinned else est.confidence(supports=1, contrary=0),
        provenance=op.provenance,
        ids=ids,
    ).model_copy(update={"supersedes": (current.item_id,)})
    working[successor.item_id] = successor
    working[current.item_id] = current.transition(
        Lifecycle.SUPERSEDED, superseded_by=successor.item_id
    )
    hints[successor.item_id] = surfaces(obs)
    return [applied(index, op.op, "supersede", (successor.item_id, current.item_id))], hints
