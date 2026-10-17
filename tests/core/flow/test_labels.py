"""Labels from provenance (ADR-0033 decisions 1-3): pure resolution over manifests and entries."""

from datetime import UTC, datetime

from ppma.core.flow.labels import SENSITIVE, Labeller, entry_sources, flow_of
from ppma.core.surface.entry import (
    UNKNOWN_SOURCE,
    Claim,
    Entry,
    EventSource,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from ppma_contracts.manifest import AppManifest, EventTypeDecl

T0 = datetime(2026, 10, 17, tzinfo=UTC)
MEAL = EventSource(app="diet", type="diet.meal_logged")
BLOCK = EventSource(app="calendar", type="calendar.block_added")


def _manifest(app: str, event_type: str, sensitivity: str | None) -> AppManifest:
    return AppManifest(
        app=app,
        version="1",
        display_name=app,
        emits=(
            EventTypeDecl(
                type=event_type, description="e", payload_schema={}, sensitivity=sensitivity
            ),
        ),
    )


LABELLER = Labeller(
    {
        "diet": _manifest("diet", MEAL.type or "", "health"),
        "calendar": _manifest("calendar", BLOCK.type or "", "general"),
    },
    {},
)


def _entry(entry_id: str, *sources: EventSource, links: tuple[str, ...] = ()) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text=entry_id),
        origin=Origin.EXTRACTED,
        confidence=0.9,
        tier=Tier.PROFILE,
        times=Times(first_seen=T0, last_seen=T0, last_changed=T0),
        links=tuple(Link(kind=LinkKind.DERIVED_FROM, to=to) for to in links),
        shaped_by=sources,
    )


def test_a_declared_label_is_used() -> None:
    assert LABELLER.labels(MEAL) == {"health"}
    assert LABELLER.labels(BLOCK) == {"general"}


def test_unknown_is_sensitive() -> None:
    assert LABELLER.labels(EventSource(app="diet", type="diet.other")) == SENSITIVE
    assert LABELLER.labels(EventSource(app="mail", type="mail.received")) == SENSITIVE
    assert LABELLER.labels(EventSource(app="diet", type="user.request")) == SENSITIVE
    assert LABELLER.labels(UNKNOWN_SOURCE) == SENSITIVE


def test_the_owners_label_wins() -> None:
    owned = Labeller(LABELLER.manifests, {"calendar.block_added": "personal"})
    assert owned.labels(BLOCK) == {"personal"}


def test_links_are_followed_and_untraced_entries_are_unknown() -> None:
    entries = {
        "meal": _entry("meal", MEAL),
        "plan": _entry("plan", BLOCK, links=("meal", "gone")),
        "old": _entry("old").model_copy(update={"shaped_by": None}),
    }
    assert entry_sources(entries, ["plan"]) == {BLOCK, MEAL, UNKNOWN_SOURCE}
    assert entry_sources(entries, ["old"]) == {UNKNOWN_SOURCE}


def test_flow_of_falls_back_to_the_surface_when_nothing_is_bound() -> None:
    entries = {"meal": _entry("meal", MEAL), "block": _entry("block", BLOCK)}
    bound = flow_of(LABELLER, entries, bound=["block"], surface=["meal", "block"])
    assert bound == {("calendar", "general")}
    unbound = flow_of(LABELLER, entries, bound=[], surface=["meal", "block"])
    assert unbound == {("calendar", "general"), ("diet", "health")}
    woke = flow_of(LABELLER, entries, bound=["block"], woke=["meal"])
    assert woke == {("calendar", "general"), ("diet", "health")}


def test_an_empty_record_is_unknown_not_nothing() -> None:
    entries = {"blank": _entry("blank")}
    assert entries["blank"].shaped_by == ()
    assert entry_sources(entries, ["blank"]) == {UNKNOWN_SOURCE}
