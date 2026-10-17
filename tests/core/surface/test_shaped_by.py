"""Entries record the events that shaped them (ADR-0033 decision 2); the Core writes it."""

from ppma.core.surface.entry import Claim, Entry, EventSource, Origin, Tier
from ppma.core.surface.primitives import Actor, add_evidence, create_entry, set_claim, set_until
from tests.core.surface.helpers import T0, at

DIET = EventSource(app="diet", type="diet.meal_logged")
MAIL = EventSource(app="mail", type="mail.received")


def _actor(*sources: EventSource, core: bool = False) -> Actor:
    return Actor(
        event_id="ev",
        at=T0,
        source_app=None if core else "diet",
        user=False,
        core=core,
        sources=sources,
    )


def _create(entries: dict[str, Entry], actor: Actor) -> Entry:
    return create_entry(
        entries,
        actor,
        entry_id="e1",
        category="situation",
        claim=Claim(text="Dinner was 1400 kcal"),
        confidence=0.8,
        tier=Tier.SITUATION,
        until=at(24),
        origin=Origin.EXTRACTED,
        source_app=None,
    )


def test_creation_records_the_actors_sources() -> None:
    entries: dict[str, Entry] = {}
    assert _create(entries, _actor(DIET)).shaped_by == (DIET,)


def test_a_change_or_evidence_adds_its_sources_once() -> None:
    entries: dict[str, Entry] = {}
    _create(entries, _actor(DIET))
    set_claim(entries, _actor(MAIL), "e1", Claim(text="Dinner was 1500 kcal"))
    add_evidence(entries, _actor(DIET), "e1", "again")
    assert entries["e1"].shaped_by == (DIET, MAIL)


def test_the_core_actor_adds_nothing_of_its_own() -> None:
    entries: dict[str, Entry] = {}
    _create(entries, _actor(DIET))
    set_until(entries, _actor(core=True), "e1", at(48))
    assert entries["e1"].shaped_by == (DIET,)


def test_an_entry_stored_before_the_field_stays_unknown() -> None:
    entries: dict[str, Entry] = {}
    old = _create(entries, _actor(DIET)).model_copy(update={"shaped_by": None})
    entries["e1"] = old
    add_evidence(entries, _actor(MAIL), "e1", "again")
    assert entries["e1"].shaped_by is None
    assert (
        Entry.model_validate(old.model_dump(mode="json", exclude={"shaped_by"})).shaped_by is None
    )
