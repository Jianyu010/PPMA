"""Surface reducer: spawn/attach/bump/detach, attention, pending work (ADR-0018, ADR-0019 §4)."""

import pytest

from ppma.core.memory import (
    AttentionSignal,
    CommandSettled,
    Hub,
    HubItem,
    HubStatus,
    ItemDeltaChange,
    SpawnPolicy,
    SurfacePolicies,
    TimerKind,
    ViewDelta,
    maintain_surface,
)
from ppma.core.memory.hub import HubItemRole
from ppma.core.memory.surface_types import Attach, AttentionTick, ResolveHub, Spawn, Split
from ppma.core.memory.types import Origin, Tier
from tests.core.memory.helpers import T0, at, counter_ids, prov

_IDS = counter_ids("h")


def delta(
    item_id: str = "m1",
    *,
    category: str = "pattern",
    confidence: float = 0.8,
    op: str = "added",
    identity_key: str = "k1",
    **kw: object,
) -> ViewDelta:
    base: dict[str, object] = dict(
        item_id=item_id,
        category=category,
        identity_key=identity_key,
        op=op,
        text="runs Mon-Sat ~07:00",
        confidence=confidence,
        origin=Origin.APP_FACT,
        pinned=False,
        tier=Tier.STM,
    )
    base.update(kw)
    return ViewDelta(**base)


def change(d: ViewDelta) -> ItemDeltaChange:
    return ItemDeltaChange(delta=d)


def hub(**kw: object) -> Hub:
    base: dict[str, object] = dict(
        hub_id="h1", summary="watching", i0=1.0, t0=T0, provenance=prov()
    )
    base.update(kw)
    return Hub(**base)


def policies(*, min_priority: float = 0.0, goal_bonus: float = 0.2) -> SurfacePolicies:
    return SurfacePolicies(spawn=SpawnPolicy(min_priority=min_priority, goal_bonus=goal_bonus))


def hitem(
    item_id: str, role: HubItemRole = HubItemRole.SUBJECT, identity_key: str = "k1"
) -> HubItem:
    return HubItem(item_id=item_id, role=role, identity_key=identity_key)


def test_spawns_a_hub_for_new_evidence_above_threshold() -> None:
    result = maintain_surface(
        (), (change(delta()),), at=T0, policies=policies(min_priority=0.5), ids=_IDS
    )
    assert len(result.hubs) == 1
    spawned = result.hubs[0]
    assert spawned.items[0].item_id == "m1"
    assert spawned.items[0].role is HubItemRole.SUBJECT
    assert spawned.i0 == pytest.approx(0.64)  # pattern salience 0.8 * confidence 0.8
    assert [op.kind for op in result.operations] == ["spawn"]
    assert result.timer_intents


def test_quiet_item_does_not_spawn() -> None:
    result = maintain_surface(
        (), (change(delta(confidence=0.3)),), at=T0, policies=policies(min_priority=0.5), ids=_IDS
    )
    assert result.hubs == ()
    assert result.operations == ()


def test_user_request_always_surfaces() -> None:
    quiet = delta(confidence=0.01, always_surface=True)
    result = maintain_surface(
        (), (change(quiet),), at=T0, policies=policies(min_priority=0.9), ids=_IDS
    )
    assert len(result.hubs) == 1
    assert result.operations[0].kind == "spawn"


def test_contested_pair_always_surfaces() -> None:
    somewhere = hub(items=(hitem("m1", HubItemRole.SUBJECT, "k1"),))
    rival = delta(item_id="m2", confidence=0.0, contested=True, links=("m1",))
    result = maintain_surface(
        (somewhere,), (change(rival),), at=T0, policies=policies(min_priority=0.9), ids=_IDS
    )
    assert result.hubs[0].items[-1].role is HubItemRole.CONTESTED


def test_new_item_attaches_to_a_hub_with_the_same_identity() -> None:
    existing = hub(items=(hitem("m1", HubItemRole.SUBJECT, "k1"),))
    result = maintain_surface(
        (existing,),
        (change(delta(item_id="m2", identity_key="k1")),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert {i.item_id for i in result.hubs[0].items} == {"m1", "m2"}
    assert "attach" in [op.kind for op in result.operations]
    assert "spawn" not in [op.kind for op in result.operations]


def test_new_evidence_bumps_but_repeat_support_does_not() -> None:
    existing = hub(items=(hitem("m1", HubItemRole.SUBJECT, "k1"),))
    bumped = maintain_surface(
        (existing,),
        (change(delta(item_id="m2", identity_key="k1")),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" in [op.kind for op in bumped.operations]
    repeat = maintain_surface(
        (bumped.hubs[0],),
        (change(delta(item_id="m2", identity_key="k1", op="updated")),),
        at=at(1),
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" not in [op.kind for op in repeat.operations]


def test_retired_item_detaches_without_bump_and_resolves_an_idle_hub() -> None:
    existing = hub(items=(hitem("m1", HubItemRole.SUBJECT, "k1"),))
    result = maintain_surface(
        (existing,),
        (change(delta(item_id="m1", op="retired")),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    settled = result.hubs[0]
    assert settled.items == ()
    assert settled.status is HubStatus.RESOLVED
    kinds = [op.kind for op in result.operations]
    assert "detach" in kinds
    assert "resolve" in kinds
    assert "bump" not in kinds


def test_pending_work_keeps_a_hub_open() -> None:
    existing = hub(items=(hitem("m1", HubItemRole.SUBJECT, "k1"),), open_command_ids=("c1",))
    result = maintain_surface(
        (existing,),
        (change(delta(item_id="m1", op="retired")),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert result.hubs[0].status is not HubStatus.RESOLVED
    assert result.hubs[0].open_command_ids == ("c1",)


def test_outcome_settles_only_its_own_command() -> None:
    existing = hub(open_command_ids=("c1", "c2"))
    one = maintain_surface(
        (existing,),
        (CommandSettled(command_id="c1", status="expired"),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert one.hubs[0].open_command_ids == ("c2",)
    two = maintain_surface(
        (one.hubs[0],),
        (CommandSettled(command_id="c2", status="executed"),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert two.hubs[0].open_command_ids == ()
    assert two.hubs[0].status is HubStatus.RESOLVED


def test_ignored_ask_bumps_attention_but_app_silence_does_not() -> None:
    existing = hub(i0=0.5, open_command_ids=("c1",))
    bumped = maintain_surface(
        (existing,),
        (AttentionSignal(command_id="c1", effect="ignored"),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" in [op.kind for op in bumped.operations]
    quiet = maintain_surface(
        (existing,),
        (AttentionSignal(command_id="c1", effect="no_outcome"),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" not in [op.kind for op in quiet.operations]


def test_ignored_ask_already_unlinked_by_expiry_bumps_its_recorded_hub() -> None:
    existing = hub(i0=0.5)  # PPMA's own no_outcome expiry already removed the link
    unlinked = maintain_surface(
        (existing,),
        (AttentionSignal(command_id="c1", effect="ignored"),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" not in [op.kind for op in unlinked.operations]
    recorded = maintain_surface(
        (existing,),
        (AttentionSignal(command_id="c1", effect="ignored", hub_id=existing.hub_id),),
        at=T0,
        policies=policies(),
        ids=_IDS,
    )
    assert "bump" in [op.kind for op in recorded.operations]
    assert recorded.hubs[0].i0 == pytest.approx(0.7)


def test_resolve_floor_crossing_retires_attention_not_memory() -> None:
    existing = hub(i0=0.1, items=(hitem("m1", HubItemRole.SUBJECT, "k1"),))
    result = maintain_surface((existing,), (AttentionTick(),), at=T0, policies=policies(), ids=_IDS)
    assert result.hubs[0].status is HubStatus.WATCHING
    assert {i.item_id for i in result.hubs[0].items} == {"m1"}


def test_timer_intents_carry_an_inspectable_generation() -> None:
    existing = hub(open_command_ids=("c1",))
    result = maintain_surface((existing,), (AttentionTick(),), at=T0, policies=policies(), ids=_IDS)
    assert result.timer_intents
    assert result.hubs[0].crossing_generation >= 1
    assert all(i.generation == result.hubs[0].crossing_generation for i in result.timer_intents)


def test_hold_until_emits_a_hold_timer() -> None:
    existing = hub(hold_until=at(5), open_command_ids=("c1",))
    result = maintain_surface((existing,), (AttentionTick(),), at=T0, policies=policies(), ids=_IDS)
    assert any(
        i.kind is TimerKind.HOLD_UNTIL and i.crossing_at == at(5) for i in result.timer_intents
    )


def test_goal_links_boost_spawn_priority() -> None:
    boosted = delta(confidence=0.5, goal_linked=True, category="commitment")  # 0.8*0.5+0.2
    result = maintain_surface(
        (), (change(boosted),), at=T0, policies=policies(min_priority=0.45), ids=_IDS
    )
    assert len(result.hubs) == 1
    plain = delta(item_id="m2", confidence=0.5, category="commitment")
    quiet = maintain_surface(
        (), (change(plain),), at=T0, policies=policies(min_priority=0.45), ids=_IDS
    )
    assert quiet.hubs == ()


def test_merge_and_split_operations_are_declared() -> None:
    assert Attach(hub_id="h1", item_id="m1").kind == "attach"
    assert Spawn(hub_id="h2", item_id="m1", summary="s").kind == "spawn"
    assert ResolveHub(hub_id="h1", reason="idle").kind == "resolve"
    assert Split(hub_id="h1", new_hub_id="h2", item_ids=("m1",)).kind == "split"


def test_unrelated_item_does_not_rearm_existing_hub_timers() -> None:
    existing = hub().with_crossings(T0, policies().attention)
    result = maintain_surface(
        (existing,),
        (ItemDeltaChange(delta=delta("unrelated", identity_key="other")),),
        at=at(1),
        policies=policies(),
        ids=_IDS,
    )
    retained = next(value for value in result.hubs if value.hub_id == existing.hub_id)
    assert retained == existing
    assert all(intent.hub_id != existing.hub_id for intent in result.timer_intents)


def test_a_replaced_claim_refreshes_the_summary_without_a_bump() -> None:
    existing = hub(summary="runs Mon-Sat ~07:00", items=(hitem("m1"),))
    result = maintain_surface(
        (existing,),
        (change(delta(op="updated", text="runs Mon-Fri ~06:30")),),
        at=at(1),
        policies=policies(),
        ids=_IDS,
    )
    assert result.hubs[0].summary == "runs Mon-Fri ~06:30"
    assert result.hubs[0].i0 == existing.i0
    assert "bump" not in [op.kind for op in result.operations]


def test_an_attached_item_that_becomes_contested_changes_role() -> None:
    existing = hub(items=(hitem("m1"),))
    contested = maintain_surface(
        (existing,),
        (change(delta(op="updated", contested=True)),),
        at=at(1),
        policies=policies(),
        ids=_IDS,
    )
    assert contested.hubs[0].items[0].role is HubItemRole.CONTESTED
    settled = maintain_surface(
        contested.hubs,
        (change(delta(op="updated", contested=False)),),
        at=at(2),
        policies=policies(),
        ids=_IDS,
    )
    assert settled.hubs[0].items[0].role is HubItemRole.SUBJECT


def test_an_update_to_a_secondary_item_keeps_the_hub_summary() -> None:
    existing = hub(summary="70 kg by Dec 31", items=(hitem("g1"), hitem("m2")))
    result = maintain_surface(
        (existing,),
        (change(delta(item_id="m2", op="updated", text="1650 kcal")),),
        at=at(1),
        policies=policies(),
        ids=_IDS,
    )
    assert result.hubs[0].summary == "70 kg by Dec 31"
