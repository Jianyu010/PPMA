"""Shared reducer support: result models, evidence/authority rules and item builders.

Used by ``memory.reducer`` and ``memory.verbs``; holds no entry point and performs no I/O.
"""

from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ppma.core.memory.categories import CategorySpec
from ppma.core.memory.item import Claim, MemoryItem, Replica
from ppma.core.memory.observation import Observation
from ppma.core.memory.operations import MemoryOperation
from ppma.core.memory.policies import PromotionEvidence, SupportEstimator
from ppma.core.memory.types import Origin, Provenance, Tier
from ppma_contracts.ids import new_ulid

IdFactory = Callable[[], str]
DEFAULT_IDS: IdFactory = new_ulid

AUTHORITY_CONFIDENCE = 1.0
"""The confidence of an app-held record reported by its authoritative source (ADR-0016 §3)."""


class AppliedOperation(BaseModel):
    """One operation's effect: the requested verb, the verb actually applied, and its items."""

    model_config = ConfigDict(frozen=True)

    index: int
    requested_op: str
    effective_op: str
    item_ids: tuple[str, ...]
    note: str | None = None


class ViewDelta(BaseModel):
    """One memory change, enough for integration to derive a memory-view delta (ADR-0016 §7)."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    category: str
    identity_key: str
    op: Literal["added", "updated", "retired"]
    text: str
    confidence: float
    origin: Origin
    pinned: bool
    tier: Tier
    contested: bool = False
    always_surface: bool = False
    goal_linked: bool = False
    links: tuple[str, ...] = ()
    superseded_by: str | None = None


class ReductionResult(BaseModel):
    """The new items, the applied-operation history and the view deltas (ADR-0016)."""

    model_config = ConfigDict(frozen=True)

    items: tuple[MemoryItem, ...]
    applied: tuple[AppliedOperation, ...]
    view_deltas: tuple[ViewDelta, ...]


def applied(
    index: int,
    requested_op: str,
    effective_op: str,
    item_ids: tuple[str, ...] = (),
    note: str | None = None,
) -> AppliedOperation:
    """Build one applied-operation record (keyword helper for the verb handlers)."""
    return AppliedOperation(
        index=index,
        requested_op=requested_op,
        effective_op=effective_op,
        item_ids=item_ids,
        note=note,
    )


Working = dict[str, MemoryItem]
"""The mutable item map a reduction works on."""
Hints = dict[str, bool]
"""Per-item surface hints for user requests or explicitly actionable occurrences."""
Outcome = tuple[list[AppliedOperation], Hints]
"""What a verb handler returns: applied records plus hints."""


def surfaces(observation: Observation) -> bool:
    """True when the observation's item must surface regardless of the spawn policy.

    A user request or actionable occurrence (``always_surface``) bypasses the spawn threshold.
    The item remains in its memory category; this hint changes surface eligibility only.
    """
    return observation.request or observation.always_surface


def supports(replicas: Sequence[Replica]) -> int:
    return sum(1 for r in replicas if r.supports)


def contrary(replicas: Sequence[Replica]) -> int:
    return sum(1 for r in replicas if not r.supports)


def distinct_days(replicas: Sequence[Replica]) -> int:
    return len({r.observed_at.date() for r in replicas})


def confidence(spec: CategorySpec, replicas: Sequence[Replica], est: SupportEstimator) -> float:
    return est.confidence(supports=supports(replicas), contrary=contrary(replicas))


def user_authority(observation: Observation) -> bool:
    """An eligible explicit user assertion; the only pin-changing authority besides identity."""
    return observation.origin is Origin.USER and observation.assertion


def authoritative_source(spec: CategorySpec, item: MemoryItem) -> str | None:
    """The app known to own this item's identity (identity field, or its creating source)."""
    field = spec.authority.identity_source_field
    if field is not None:
        raw = item.claim.data.get(field)
        if raw not in (None, ""):
            return str(raw)
    if item.replicas:
        return item.replicas[0].source.app
    return None


def field_owner(spec: CategorySpec, claim: Claim) -> str | None:
    """The source named by the identity-bound field of a *new* claim, if any."""
    field = spec.authority.identity_source_field
    if field is None:
        return None
    raw = claim.data.get(field)
    return None if raw in (None, "") else str(raw)


def is_verified(spec: CategorySpec, item: MemoryItem, observation: Observation) -> bool:
    """True when this conflicting value may replace or supersede the item (ADR-0016 §3)."""
    if user_authority(observation) and spec.authority.user_assertion_verifies:
        return True
    owner = authoritative_source(spec, item)
    return (
        owner is not None
        and observation.source.app == owner
        and observation.origin is (Origin.APP_FACT)
    )


def authority_trusted(spec: CategorySpec, observation: Observation) -> bool:
    """True when a *new* observation is authoritative enough to promote on arrival."""
    if user_authority(observation):
        return True
    owner = field_owner(spec, observation.claim)
    return (
        owner is not None
        and observation.origin is Origin.APP_FACT
        and (observation.source.app == owner)
    )


def app_authority(spec: CategorySpec, observation: Observation) -> bool:
    """True when the app named by the claim's identity source reports the record (never a user).

    Such a record is the app's own statement (ADR-0016 §3): it takes the ``app`` origin and the
    source's authority instead of an observation count. A user assertion is ``user``, not ``app``.
    Only categories whose promotion rests on that authority (``authority_promotes``, e.g. ``goal``)
    qualify; a ``fact`` that merely names its reporting app stays an adopted, counted app fact.
    """
    return (
        spec.promotion.authority_promotes
        and observation.origin is Origin.APP_FACT
        and authority_trusted(spec, observation)
    )


def replica_app_authority(spec: CategorySpec, item: MemoryItem, rep: Replica) -> bool:
    """True when ``rep`` is a report from the app that owns ``item``'s current claim.

    As for :func:`app_authority`, only an authority-promoted category (``goal``) qualifies.
    """
    if not spec.promotion.authority_promotes:
        return False
    owner = field_owner(spec, item.claim)
    return owner is not None and rep.origin is Origin.APP_FACT and rep.source.app == owner


def replica(observation: Observation, ids: IdFactory) -> Replica:
    return Replica(
        replica_id=ids(),
        event_id=observation.source.event_id,
        source=observation.source,
        observed_at=observation.observed_at,
        claim=observation.claim,
        confidence=observation.confidence,
        origin=observation.origin,
        created_at=observation.observed_at,
    )


def new_item(
    spec: CategorySpec,
    observation: Observation,
    rep: Replica,
    *,
    tier: Tier,
    pinned: bool,
    conf: float,
    provenance: Provenance,
    ids: IdFactory,
) -> MemoryItem:
    authoritative = app_authority(spec, observation)
    identity = spec.identity_parts(observation.claim)
    # ``Origin.APP`` is derived from a verified authority, never inherited from an observation that
    # merely claims it (ADR-0016 §3): an unverified app origin falls back to a plain app fact.
    if authoritative:
        origin = Origin.APP
    elif observation.origin is Origin.APP:
        origin = Origin.APP_FACT
    else:
        origin = observation.origin
    return MemoryItem(
        item_id=ids(),
        category=spec.name,
        identity_key=CategorySpec.identity_key_from_parts(identity),
        identity=identity,
        claim=observation.claim,
        replicas=(rep,),
        confidence=AUTHORITY_CONFIDENCE if authoritative else conf,
        tier=tier,
        pinned=pinned,
        origin=origin,
        created_at=observation.observed_at,
        last_reinforced_at=observation.observed_at,
        provenance=provenance,
    )


def attach(item: MemoryItem, rep: Replica, spec: CategorySpec, est: SupportEstimator) -> MemoryItem:
    """Add evidence once; the app's own record and pins never change confidence (ADR-0016 §3)."""
    if item.has_replica(rep.event_id):
        return item
    updated = item.with_replica(rep, rep.observed_at)
    # A user pin comes first (invariant 11): an app report adds evidence but never takes over the
    # user's own assertion (origin and pin stay).
    if item.pinned:
        return updated.with_confidence(1.0)
    if item.origin is Origin.APP or replica_app_authority(spec, item, rep):
        return updated.model_copy(update={"origin": Origin.APP, "confidence": AUTHORITY_CONFIDENCE})
    return updated.with_confidence(confidence(spec, updated.replicas, est))


def promote_item(item: MemoryItem, spec: CategorySpec, authority: str | None) -> MemoryItem:
    evidence = PromotionEvidence(
        policy=f"{spec.name}/promote",
        replica_ids=tuple(r.replica_id for r in item.replicas),
        distinct_days=distinct_days(item.replicas),
        supports=supports(item.replicas),
        contrary=contrary(item.replicas),
        authority=authority,
    )
    return item.model_copy(update={"tier": Tier.LTM, "promotion_evidence": evidence})


def rejected(index: int, operation: MemoryOperation, note: str) -> AppliedOperation:
    return applied(
        index=index, requested_op=operation.op, effective_op="rejected", item_ids=(), note=note
    )
