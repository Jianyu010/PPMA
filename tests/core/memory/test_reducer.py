"""Memory reducer semantics: the contradiction rule, pins, tiers, statistics (ADR-0016/0017)."""

from collections.abc import Sequence
from datetime import datetime, timedelta

import pytest

from ppma.core.memory import (
    Claim,
    Deactivate,
    InactiveItemError,
    InvalidOperationError,
    LinkOp,
    MemoryItem,
    MemoryOperation,
    Observation,
    Observe,
    Promote,
    ReductionResult,
    Reinforce,
    Replace,
    Resolve,
    Supersede,
    UnknownItemError,
    apply_operations,
)
from ppma.core.memory.categories import (
    DEFAULT_REGISTRY,
    Authority,
    CategoryRegistry,
    CategorySpec,
    PromotionPolicy,
)
from ppma.core.memory.types import JsonValue, Lifecycle, LinkRelation, Origin, Tier
from tests.core.memory.helpers import T0, at, counter_ids, observe_op, prov, source

_IDS = counter_ids("x")
Data = dict[str, JsonValue]


def run(
    items: Sequence[MemoryItem],
    ops: Sequence[MemoryOperation],
    *,
    registry: CategoryRegistry | None = None,
) -> ReductionResult:
    if registry is not None:
        return apply_operations(items, ops, ids=_IDS, categories=registry)
    return apply_operations(items, ops, ids=_IDS)


def _goal(
    event_id: str = "e1",
    app: str = "health",
    when: datetime = T0,
    origin: Origin = Origin.APP_FACT,
    target: int = 70,
    assertion: bool = False,
    request: bool = False,
) -> Observe:
    data: Data = {
        "owner": "user",
        "source": app,
        "goal_id": "g1",
        "target": target,
        "by": "2026-12-31",
    }
    return observe_op(
        "goal",
        data,
        text="70 kg by Dec 31",
        app=app,
        event_id=event_id,
        when=when,
        origin=origin,
        assertion=assertion,
        request=request,
    )


def _fact(
    event_id: str = "e1",
    app: str = "health",
    value: float = 78.4,
    when: datetime = T0,
) -> Observe:
    data: Data = {"subject": "user", "predicate": "weight", "scope": "global", "value": value}
    return observe_op("fact", data, text=f"{value} kg", app=app, event_id=event_id, when=when)


def test_observe_creates_an_stm_item_with_evidence_based_confidence() -> None:
    result = run((), (_fact(),))
    assert len(result.items) == 1
    (item,) = result.items
    assert item.tier is Tier.STM
    assert not item.pinned
    assert item.category == "fact"
    assert item.confidence == pytest.approx(2 / 3)  # Beta(1,1) with one support -> 2/3
    assert len(item.replicas) == 1
    assert item.replicas[0].event_id == "e1"
    assert [a.effective_op for a in result.applied] == ["observe"]
    assert result.view_deltas[0].op == "added"


def test_authoritative_goal_observes_then_promotes_in_one_transaction() -> None:
    result = run((), (_goal(),))
    (item,) = result.items
    assert item.tier is Tier.LTM
    assert not item.pinned
    assert item.promotion_evidence is not None
    assert item.promotion_evidence.authority == "health"
    assert [a.effective_op for a in result.applied] == ["observe", "promote"]


def test_inferred_goal_stays_stm_and_is_never_pinned() -> None:
    result = run((), (_goal(origin=Origin.INFERRED),))
    (item,) = result.items
    assert item.tier is Tier.STM
    assert not item.pinned
    assert item.promotion_evidence is None


def test_authoritative_app_goal_carries_the_app_origin_and_authority_confidence() -> None:
    """An app-held goal is the app's own record: origin ``app``, not an observation count."""
    result = run((), (_goal(),))
    (item,) = result.items
    assert item.origin is Origin.APP
    assert item.confidence == 1.0


def test_inferred_goal_keeps_the_count_based_confidence() -> None:
    result = run((), (_goal(origin=Origin.INFERRED),))
    (item,) = result.items
    assert item.origin is Origin.INFERRED
    assert item.confidence == pytest.approx(2 / 3)


def test_a_raw_app_origin_without_verified_authority_is_not_preserved() -> None:
    # ``Origin.APP`` is derived from a verified app report, never read from an observation.
    result = run((), (_goal(origin=Origin.APP),))
    (item,) = result.items
    assert item.origin is Origin.APP_FACT
    assert item.confidence == pytest.approx(2 / 3)


def test_reinforced_app_goal_keeps_its_authority_confidence() -> None:
    first = run((), (_goal(),))
    result = run(first.items, (_goal(event_id="e2", when=at(1)),))
    (item,) = result.items
    assert len(item.replicas) == 2
    assert item.origin is Origin.APP
    assert item.confidence == 1.0


def test_an_app_report_never_takes_over_a_user_pinned_goal() -> None:
    # Invariant 11: the user's own assertion stays the user's, even when the owning app later
    # reports the same goal (it adds evidence, but origin and pin are not overridden).
    first = run((), (_goal(origin=Origin.USER, assertion=True),))
    (pinned,) = first.items
    assert pinned.pinned
    assert pinned.origin is Origin.USER
    result = run(first.items, (_goal(event_id="e2", when=at(1)),))
    (item,) = result.items
    assert item.pinned
    assert item.origin is Origin.USER
    assert item.confidence == 1.0


def test_a_source_carrying_fact_stays_an_app_fact_with_count_confidence() -> None:
    # Review P1 on #139: only categories that promote on authority (goal) get the `app` origin.
    # A fact naming its reporting app as `source` stays an adopted app fact, counted.
    data: Data = {
        "subject": "user",
        "predicate": "anomaly",
        "scope": "e1",
        "source": "health",
    }
    result = run((), (observe_op("fact", data, text="anomaly", app="health", event_id="e1"),))
    (item,) = result.items
    assert item.origin is Origin.APP_FACT
    assert item.confidence == pytest.approx(2 / 3)
    second = run(
        result.items,
        (observe_op("fact", data, text="anomaly", app="health", event_id="e2", when=at(1)),),
    )
    (again,) = second.items
    assert again.origin is Origin.APP_FACT
    assert again.confidence < 1.0


def test_explicit_user_goal_is_pinned_ltm() -> None:
    result = run((), (_goal(app="user", origin=Origin.USER, assertion=True),))
    (item,) = result.items
    assert item.tier is Tier.LTM
    assert item.pinned
    assert item.confidence == 1.0


def test_same_source_conflict_replaces_an_stm_claim() -> None:
    first = run((), (_fact(value=78.4),))
    result = run(first.items, (_fact(event_id="e2", value=77.0, when=at(1)),))
    assert len(result.items) == 1
    (item,) = result.items
    assert item.item_id == first.items[0].item_id
    assert item.claim.data["value"] == 77.0
    assert {r.event_id for r in item.replicas} == {"e1", "e2"}
    assert [a.effective_op for a in result.applied] == ["replace"]
    assert result.view_deltas[0].op == "updated"


def test_different_source_conflict_leaves_both_active_and_contested() -> None:
    first = run((), (_fact(value=78.4),))
    result = run(first.items, (_fact(event_id="e2", app="diet", value=77.0, when=at(1)),))
    assert len(result.items) == 2
    old = next(i for i in result.items if i.replicas[0].event_id == "e1")
    new = next(i for i in result.items if i.replicas[0].event_id == "e2")
    assert old.active
    assert new.active
    assert LinkRelation.CONTRADICTS in {link.relation for link in old.links}
    assert any(link.target_id == old.item_id for link in new.links)
    assert [a.effective_op for a in result.applied] == ["contradict"]
    assert all(d.contested for d in result.view_deltas)


def test_same_source_conflict_supersedes_an_ltm_claim_keeping_history() -> None:
    first = run((), (_goal(target=70),))
    old = first.items[0]
    result = run(first.items, (_goal(event_id="e2", when=at(1), target=68),))
    active = [i for i in result.items if i.active]
    retired = [i for i in result.items if not i.active]
    assert len(active) == 1
    assert len(retired) == 1
    assert retired[0].item_id == old.item_id
    assert retired[0].lifecycle is Lifecycle.SUPERSEDED
    assert retired[0].superseded_by == active[0].item_id
    assert active[0].supersedes == (old.item_id,)
    assert [a.effective_op for a in result.applied] == ["supersede"]
    assert {d.op for d in result.view_deltas} == {"added", "retired"}


def test_pinned_support_adds_evidence_without_changing_pin_state() -> None:
    pinned = run(
        (),
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                app="user",
                origin=Origin.USER,
                assertion=True,
            ),
        ),
    )
    original = pinned.items[0]
    assert original.pinned
    assert original.confidence == 1.0
    result = run(
        pinned.items,
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                event_id="e2",
                app="diet",
            ),
        ),
    )
    (item,) = result.items
    assert item.pinned
    assert item.confidence == 1.0
    assert item.tier is Tier.LTM
    assert item.claim == original.claim
    assert {r.event_id for r in item.replicas} == {"e1", "e2"}


def test_pinned_conflict_stays_separate_and_never_touches_the_pin() -> None:
    pinned = run(
        (),
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                app="user",
                origin=Origin.USER,
                assertion=True,
            ),
        ),
    )
    original = pinned.items[0]
    result = run(
        pinned.items,
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "evening"},
                event_id="e2",
                app="diet",
            ),
        ),
    )
    pin = next(i for i in result.items if i.item_id == original.item_id)
    rival = next(i for i in result.items if i.item_id != original.item_id)
    assert pin.pinned
    assert pin.tier is Tier.LTM
    assert pin.claim == original.claim
    assert not rival.pinned
    assert rival.tier is Tier.STM
    assert pin.active
    assert rival.active
    assert [a.effective_op for a in result.applied] == ["contradict"]


def test_explicit_user_revision_supersedes_a_pin() -> None:
    pinned = run(
        (),
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                app="user",
                origin=Origin.USER,
                assertion=True,
            ),
        ),
    )
    old = pinned.items[0]
    result = run(
        pinned.items,
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "evening"},
                event_id="e2",
                app="user",
                origin=Origin.USER,
                assertion=True,
                when=at(1),
            ),
        ),
    )
    old_now = next(i for i in result.items if i.item_id == old.item_id)
    new = next(i for i in result.items if i.item_id != old.item_id)
    assert old_now.lifecycle is Lifecycle.SUPERSEDED
    assert new.pinned
    assert new.tier is Tier.LTM


def test_procedure_user_assertion_is_learnable_stm_never_pinned() -> None:
    data = {
        "trigger": "diet.meal_logged",
        "action": "consider diet.energy_balance",
        "scope": "suite",
    }
    result = run(
        (), (observe_op("procedure", data, app="user", origin=Origin.USER, assertion=True),)
    )
    (item,) = result.items
    assert not item.pinned
    assert item.tier is Tier.STM
    assert item.origin is Origin.USER


def test_guide_seeded_procedure_is_learnable_stm_never_pinned() -> None:
    data = {
        "trigger": "diet.meal_logged",
        "action": "consider diet.energy_balance",
        "scope": "suite",
    }
    result = run((), (observe_op("procedure", data, app="guide", origin=Origin.GUIDE),))
    (item,) = result.items
    assert not item.pinned
    assert item.tier is Tier.STM
    assert item.origin is Origin.GUIDE
    assert item.promotion_evidence is None


def test_contrary_statistical_observation_is_a_data_point() -> None:
    pattern: Data = {"subject": "user", "behaviour": "run", "context": "morning", "days": "Mon-Sat"}
    first = run((), (observe_op("pattern", pattern, when=T0),))
    result = run(
        first.items,
        (observe_op("pattern", {**pattern, "days": "Mon-Fri"}, event_id="e2", when=at(24)),),
    )
    assert len(result.items) == 1
    (item,) = result.items
    assert item.claim.data["days"] == "Mon-Sat"
    assert [r.supports for r in item.replicas] == [True, False]
    assert not any(link.relation is LinkRelation.CONTRADICTS for link in item.links)
    assert item.confidence < first.items[0].confidence


def test_duplicate_event_id_never_inflates_evidence() -> None:
    first = run((), (_fact(),))
    before = first.items[0].confidence
    result = run(
        first.items,
        (
            Reinforce(
                item_id=first.items[0].item_id,
                provenance=prov(),
                observation=Observation(
                    category="fact",
                    claim=Claim(
                        text="x",
                        data={
                            "subject": "user",
                            "predicate": "weight",
                            "scope": "global",
                            "value": 78.4,
                        },
                    ),
                    source=source("health", "e1"),
                    observed_at=T0,
                    confidence=0.8,
                ),
            ),
        ),
    )
    (item,) = result.items
    assert len(item.replicas) == 1
    assert item.confidence == before


def test_unknown_reference_fails_atomically() -> None:
    ops = (
        _fact(),
        Reinforce(
            item_id="ghost",
            provenance=prov(),
            observation=Observation(
                category="fact",
                claim=Claim(
                    text="x",
                    data={
                        "subject": "user",
                        "predicate": "weight",
                        "scope": "global",
                        "value": 78.4,
                    },
                ),
                source=source("health", "e9"),
                observed_at=T0,
            ),
        ),
    )
    with pytest.raises(UnknownItemError):
        run((), ops)


def test_observe_after_deactivation_creates_a_new_item_and_never_reactivates() -> None:
    first = run((), (_fact(),))
    old = first.items[0]
    dead = run(
        first.items, (Deactivate(item_id=old.item_id, reason="ttl", provenance=prov(at(1))),)
    )
    assert dead.items[0].lifecycle is Lifecycle.DEACTIVATED
    result = run(dead.items, (_fact(event_id="e2", when=at(2)),))
    assert len(result.items) == 2
    revived = next(i for i in result.items if i.active)
    assert revived.item_id != old.item_id
    assert any(
        link.relation is LinkRelation.DERIVED_FROM and link.target_id == old.item_id
        for link in revived.links
    )
    assert next(i for i in result.items if i.item_id == old.item_id).lifecycle is (
        Lifecycle.DEACTIVATED
    )


def test_explicit_verb_on_inactive_item_is_refused() -> None:
    first = run((), (_fact(),))
    old = first.items[0]
    dead = run(first.items, (Deactivate(item_id=old.item_id, reason="ttl", provenance=prov()),))
    with pytest.raises(InactiveItemError):
        run(
            dead.items,
            (
                Reinforce(
                    item_id=old.item_id,
                    provenance=prov(),
                    observation=Observation(
                        category="fact",
                        claim=old.claim,
                        source=source("health", "e2"),
                        observed_at=T0,
                    ),
                ),
            ),
        )


def test_replace_on_ltm_is_invalid() -> None:
    first = run((), (_goal(),))
    ltm = first.items[0]
    assert ltm.tier is Tier.LTM
    with pytest.raises(InvalidOperationError):
        run(
            first.items,
            (
                Replace(
                    item_id=ltm.item_id,
                    provenance=prov(),
                    observation=Observation(
                        category="goal",
                        claim=Claim(
                            text="x",
                            data={
                                "owner": "user",
                                "source": "health",
                                "goal_id": "g1",
                                "target": 68,
                            },
                        ),
                        source=source("health", "e2"),
                        observed_at=T0,
                    ),
                ),
            ),
        )


def test_promote_requires_recorded_evidence() -> None:
    first = run((), (_fact(),))
    stm = first.items[0]
    with pytest.raises(InvalidOperationError):
        run(first.items, (Promote(item_id=stm.item_id, provenance=prov(), evidence=()),))


def test_promote_requires_the_policy_to_pass() -> None:
    first = run((), (_fact(),))
    stm = first.items[0]
    replica = stm.replicas[0].replica_id
    with pytest.raises(InvalidOperationError):
        run(first.items, (Promote(item_id=stm.item_id, provenance=prov(), evidence=(replica,)),))


def test_promote_records_evidence_and_reaches_ltm() -> None:
    registry = CategoryRegistry(
        specs={
            **dict(DEFAULT_REGISTRY.specs),
            "fact": CategorySpec(
                name="fact",
                identity_fields=("subject", "predicate", "scope"),
                authority=Authority(identity_source_field="source"),
                promotion=PromotionPolicy(min_replicas=1),
            ),
        }
    )
    first = run((), (_fact(),), registry=registry)
    stm = first.items[0]
    assert stm.tier is Tier.STM
    result = run(
        first.items,
        (Promote(item_id=stm.item_id, provenance=prov(), evidence=(stm.replicas[0].replica_id,)),),
        registry=registry,
    )
    (item,) = result.items
    assert item.tier is Tier.LTM
    assert item.promotion_evidence is not None
    assert item.promotion_evidence.policy == "fact/promote"


def test_promote_on_a_pin_is_refused_without_touching_it() -> None:
    pinned = run(
        (),
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                app="user",
                origin=Origin.USER,
                assertion=True,
            ),
        ),
    )
    item = pinned.items[0]
    result = run(
        pinned.items,
        (
            Promote(
                item_id=item.item_id, provenance=prov(), evidence=(item.replicas[0].replica_id,)
            ),
        ),
    )
    assert result.items[0].tier is Tier.LTM
    assert result.items[0].pinned
    assert result.applied[0].effective_op == "rejected"


def test_resolve_requires_evidence_unless_it_is_a_user_assertion() -> None:
    first = run((), (_fact(),))
    item = first.items[0]
    with pytest.raises(InvalidOperationError):
        run(first.items, (Resolve(item_id=item.item_id, reason="cleared", provenance=prov()),))
    resolved = run(
        first.items,
        (Resolve(item_id=item.item_id, reason="cleared", evidence=("e2",), provenance=prov()),),
    )
    assert resolved.items[0].lifecycle is Lifecycle.RESOLVED
    assert resolved.view_deltas[0].op == "retired"


def test_pin_can_be_resolved_only_by_an_explicit_user_revision() -> None:
    pinned = run(
        (),
        (
            observe_op(
                "preference",
                {"person": "user", "dimension": "runs", "context": "time", "value": "morning"},
                app="user",
                origin=Origin.USER,
                assertion=True,
            ),
        ),
    )
    item = pinned.items[0]
    refused = run(
        pinned.items,
        (Resolve(item_id=item.item_id, reason="x", evidence=("e2",), provenance=prov()),),
    )
    assert refused.items[0].active
    assert refused.applied[0].effective_op == "rejected"
    ok = run(
        pinned.items,
        (
            Resolve(
                item_id=item.item_id,
                reason="user says done",
                evidence=("e2",),
                assertion=True,
                provenance=prov(),
            ),
        ),
    )
    assert ok.items[0].lifecycle is Lifecycle.RESOLVED


def test_link_adds_typed_relations_bidirectionally_for_contradiction() -> None:
    first = run((), (_fact(),))
    other = run(first.items, (_fact(event_id="e2", app="diet", value=77.0, when=at(1)),))
    a, b = [i for i in other.items]
    linked = run(
        other.items,
        (
            LinkOp(
                item_id=a.item_id,
                relation=LinkRelation.SUPPORTS,
                target_id=b.item_id,
                provenance=prov(),
            ),
        ),
    )
    a_now = next(i for i in linked.items if i.item_id == a.item_id)
    assert any(
        link.target_id == b.item_id and link.relation is LinkRelation.SUPPORTS
        for link in a_now.links
    )


def test_view_delta_carries_surface_hints() -> None:
    result = run((), (_goal(request=True),))
    delta = result.view_deltas[0]
    assert delta.always_surface
    assert delta.tier is Tier.LTM


def test_view_delta_marks_goal_linked_items() -> None:
    goal = run((), (_goal(),))
    goal_id = goal.items[0].item_id
    opinion = observe_op(
        "fact",
        {"subject": "user", "predicate": "weight", "scope": "global", "value": 78.4},
        event_id="e2",
        when=at(1),
    )
    # attach a related link from the new item to the goal via an explicit Link after observe
    observed = run(goal.items, (opinion,))
    linked = run(
        observed.items,
        (
            LinkOp(
                item_id=observed.items[-1].item_id,
                relation=LinkRelation.RELATED,
                target_id=goal_id,
                provenance=prov(),
            ),
        ),
    )
    delta = next(d for d in linked.view_deltas if d.item_id == observed.items[-1].item_id)
    assert delta.goal_linked


def test_replica_dates_count_distinct_days_for_promotion_evidence() -> None:
    pattern: Data = {"subject": "user", "behaviour": "run", "context": "morning", "days": "Mon-Sat"}
    first = run((), (observe_op("pattern", pattern, when=T0),))
    result = run(
        first.items, (observe_op("pattern", pattern, event_id="e2", when=T0 + timedelta(days=2)),)
    )
    (item,) = result.items
    assert len({r.observed_at.date() for r in item.replicas}) == 2


def test_a_reference_retired_earlier_in_the_same_batch_is_refused_atomically() -> None:
    first = run((), (_fact(),))
    old = first.items[0]
    ops = (
        Supersede(
            item_id=old.item_id,
            observation=_fact(event_id="e2", value=77.0, when=at(1)).observation,
            provenance=prov(at(1)),
        ),
        Resolve(item_id=old.item_id, reason="cleared", evidence=("e3",), provenance=prov(at(2))),
    )
    with pytest.raises(InactiveItemError):
        run(first.items, ops)
    assert first.items[0].lifecycle is Lifecycle.ACTIVE
