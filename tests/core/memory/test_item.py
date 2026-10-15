"""Item, claim, replica and link behaviour (ADR-0016 §2)."""

from ppma.core.memory import Claim, Link, MemoryItem, Replica
from ppma.core.memory.types import Lifecycle, LinkRelation, Origin, Tier
from tests.core.memory.helpers import T0, prov, source


def _item(**overrides: object) -> MemoryItem:
    base: dict[str, object] = dict(
        item_id="i1",
        category="fact",
        identity_key='{"predicate":"weight","subject":"user"}',
        identity={"subject": "user", "predicate": "weight"},
        claim=Claim(text="78.4 kg", data={"subject": "user", "predicate": "weight", "value": 78.4}),
        replicas=(),
        confidence=0.75,
        tier=Tier.STM,
        origin=Origin.APP_FACT,
        created_at=T0,
        last_reinforced_at=T0,
        provenance=prov(),
    )
    base.update(overrides)
    return MemoryItem(**base)


def _replica(event_id: str, value: float) -> Replica:
    return Replica(
        replica_id=f"r-{event_id}",
        event_id=event_id,
        source=source("health", event_id),
        observed_at=T0,
        claim=Claim(text=str(value), data={"value": value}),
        created_at=T0,
    )


def test_claim_value_key_is_order_insensitive_and_ignores_text() -> None:
    a = Claim(text="one", data={"a": 1, "b": [2, 3]})
    b = Claim(text="two", data={"b": [2, 3], "a": 1})
    assert a.value_key() == b.value_key()
    assert a.equivalent(b)


def test_claim_value_key_differs_on_value() -> None:
    a = Claim(text="x", data={"value": 1})
    assert not a.equivalent(Claim(text="x", data={"value": 2}))


def test_claim_quantity_reads_plain_number_and_structured_quantity() -> None:
    assert Claim(text="", data={"kcal": 650}).quantity("kcal") == 650
    assert Claim(text="", data={"kcal": {"value": 650, "unit": "kcal"}}).quantity("kcal") == 650
    assert Claim(text="", data={}).quantity("kcal") is None
    assert Claim(text="", data={"kcal": "lots"}).quantity("kcal") is None


def test_has_replica_dedupes_on_event_id() -> None:
    item = _item(replicas=(_replica("e1", 78.4),))
    assert item.has_replica("e1")
    assert not item.has_replica("e2")


def test_with_replica_appends_and_reinforces_time_but_preserves_identity() -> None:
    item = _item(replicas=(_replica("e1", 78.4),))
    later = T0.replace(hour=12)
    updated = item.with_replica(_replica("e2", 78.4), at=later)
    assert updated.item_id == item.item_id
    assert [r.event_id for r in updated.replicas] == ["e1", "e2"]
    assert updated.last_reinforced_at == later


def test_with_claim_changes_value_only() -> None:
    item = _item(replicas=(_replica("e1", 78.4),))
    moved = item.with_claim(Claim(text="77.0", data={"value": 77.0}), at=T0)
    assert moved.replicas == item.replicas
    assert moved.item_id == item.item_id


def test_with_link_appends_typed_link_without_duplicating() -> None:
    item = _item()
    link = Link(relation=LinkRelation.CONTRADICTS, target_id="i2")
    linked = item.with_link(link).with_link(link)
    assert linked.links == (link,)


def test_transition_sets_lifecycle_and_superseded_by() -> None:
    item = _item()
    superseded = item.transition(Lifecycle.SUPERSEDED, superseded_by="i9")
    assert superseded.lifecycle is Lifecycle.SUPERSEDED
    assert superseded.superseded_by == "i9"
    assert not superseded.active
    assert item.active
