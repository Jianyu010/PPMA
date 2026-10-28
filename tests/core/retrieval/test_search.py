"""Search: the IDs a menu ask may read, in the priority §5.1 sets (#1767)."""

from collections.abc import Mapping, Sequence

import pytest

from ppma.core.ingestor.closeness import content_words
from ppma.core.retrieval.search import search_entries
from ppma.core.retrieval.types import EntryHit, EntryQuery, EntryView, MatchReason, entry_version
from ppma.core.surface.entry import Entries, Handle, Link, LinkKind, Origin
from ppma.core.surface.handles import with_handle
from ppma.core.surface.render import OpenWorkItem
from tests.core.surface.helpers import T0, add, app_actor, at, core_actor

HIDDEN_TAIL = "quarantine"
"""A word past the menu's 100-character preview: only the full claim can find it."""


def _view(
    entries: Entries,
    *,
    open_work: Mapping[str, Sequence[OpenWorkItem]] | None = None,
    unreadable: Mapping[str, str] | None = None,
) -> EntryView:
    return EntryView(
        space="me",
        version=3,
        entries=entries,
        open_work=dict(open_work or {}),
        unreadable=dict(unreadable or {}),
    )


def _work(work_id: str, title: str) -> tuple[OpenWorkItem, ...]:
    return (OpenWorkItem(kind="command", id=work_id, title=title, status="pending", since=T0),)


def _ids(hits: Sequence[EntryHit]) -> list[str]:
    return [hit.entry_id for hit in hits]


def test_the_ids_the_wake_names_come_back_at_their_version() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    add(entries, core_actor(), entry_id="b", text="Sleeps at 23:00")
    hits = search_entries(EntryQuery(entry_refs=("b",)), _view(entries), limit=5)
    assert _ids(hits) == ["b"]
    assert hits[0].reasons == (MatchReason.ENTRY_ID,)
    assert hits[0].version == entry_version(entries["b"])
    assert hits[0].score is None


def test_a_named_id_is_never_dropped_by_the_limit() -> None:
    entries: Entries = {}
    for entry_id in ("a", "b", "c"):
        add(entries, core_actor(), entry_id=entry_id, text=f"claim {entry_id}")
    hits = search_entries(EntryQuery(entry_refs=("c", "a", "b")), _view(entries), limit=0)
    assert _ids(hits) == ["c", "a", "b"]


def test_an_id_the_view_does_not_hold_is_not_returned() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    assert search_entries(EntryQuery(entry_refs=("gone",)), _view(entries), limit=5) == ()


def test_a_named_item_resolves_inside_its_own_app_only() -> None:
    entries: Entries = {}
    health = add(
        entries,
        app_actor("health"),
        entry_id="h",
        text="Runs 5 km",
        origin=Origin.APP,
        source_app="health",
    )
    diet = add(
        entries,
        app_actor("diet"),
        entry_id="d",
        text="Eats 1,800 kcal",
        origin=Origin.APP,
        source_app="diet",
    )
    for entry, app in ((health, "health"), (diet, "diet")):
        entries[entry.entry_id] = with_handle(
            entry, Handle(app=app, item_id="g1", event_id="ev1", seen_at=T0)
        )
    hits = search_entries(EntryQuery(item_refs=(("diet", "g1"),)), _view(entries), limit=5)
    assert _ids(hits) == ["d"]
    assert hits[0].reasons == (MatchReason.HANDLE,)


def test_an_item_no_entry_holds_is_not_returned() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    assert search_entries(EntryQuery(item_refs=(("health", "g9"),)), _view(entries), limit=5) == ()


def test_a_link_root_brings_its_neighbours_one_hop_only() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="far", text="Sleeps at 23:00")
    add(
        entries,
        core_actor(),
        entry_id="near",
        text="Wakes at 07:00",
        links=(Link(kind=LinkKind.ABOUT, to="far"),),
    )
    add(
        entries,
        core_actor(),
        entry_id="root",
        text="Woke by a health event",
        links=(Link(kind=LinkKind.ABOUT, to="near"),),
    )
    hits = search_entries(EntryQuery(link_roots=("root",)), _view(entries), limit=5)
    assert _ids(hits) == ["near"]
    assert hits[0].reasons == (MatchReason.LINK,)


def test_a_link_to_an_entry_outside_the_view_is_not_followed() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="elsewhere", text="Another space's entry")
    add(
        entries,
        core_actor(),
        entry_id="root",
        text="Here",
        links=(Link(kind=LinkKind.ABOUT, to="elsewhere"),),
    )
    visible = {"root": entries["root"]}
    assert search_entries(EntryQuery(link_roots=("root",)), _view(visible), limit=5) == ()


def test_open_work_the_wake_names_finds_its_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Submit the form")
    add(entries, core_actor(), entry_id="b", text="Weight 78.4 kg")
    view = _view(entries, open_work={"a": _work("c1", "Send the form")})
    hits = search_entries(EntryQuery(work_refs=("c1",)), view, limit=5)
    assert _ids(hits) == ["a"]
    assert hits[0].reasons == (MatchReason.OPEN_WORK,)


def test_the_gates_own_selection_comes_back_as_its_own_reason() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    hits = search_entries(EntryQuery(gate_ids=("a", "gone")), _view(entries), limit=5)
    assert _ids(hits) == ["a"]
    assert hits[0].reasons == (MatchReason.GATE_SELECTED,)


def test_lexical_matching_reads_past_the_preview() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="long", text=("x" * 120) + f" {HIDDEN_TAIL}")
    hits = search_entries(EntryQuery(text=HIDDEN_TAIL), _view(entries), limit=5)
    assert _ids(hits) == ["long"]
    assert hits[0].reasons == (MatchReason.LEXICAL,)
    assert hits[0].score is not None
    assert hits[0].score > 0


def test_a_word_no_entry_shares_finds_nothing() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    assert search_entries(EntryQuery(text="marathon"), _view(entries), limit=5) == ()


def test_one_entry_matched_twice_is_one_hit_with_every_reason() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    hits = search_entries(EntryQuery(text="weight", entry_refs=("a",)), _view(entries), limit=5)
    assert _ids(hits) == ["a"]
    assert hits[0].reasons == (MatchReason.ENTRY_ID, MatchReason.LEXICAL)
    assert hits[0].strongest is MatchReason.ENTRY_ID


def test_the_same_name_in_two_facts_is_two_candidates() -> None:
    """ID04: a name several entries carry is several candidates, not one merged record.

    The score says how well the words matched the entry; it is neither an identity nor a
    confidence. So the two facts stay two IDs at their own versions, and each keeps the confidence
    it was committed with: a match score must never be read as one fact confirming another.
    """
    entries: Entries = {}
    clinic = add(
        entries,
        app_actor("clinic"),
        entry_id="clinic",
        text="Chen Wei's appointment is on Friday",
        confidence=0.9,
    )
    allergy = add(
        entries,
        app_actor("diet", when=at(1)),
        entry_id="allergy",
        text="Chen Wei is allergic to shellfish",
        confidence=0.4,
    )
    # the fixture's premises: both facts carry the words the query uses, and their confidences
    # really differ (``create_entry`` forces a USER or APP entry to 1, rule 3, so these are
    # inferred: an inferred entry keeps the confidence it was asked for)
    shared = content_words([clinic.claim.text]) & content_words([allergy.claim.text])
    assert {"chen", "wei"} <= shared
    assert (clinic.confidence, allergy.confidence) == (0.9, 0.4)
    hits = search_entries(EntryQuery(text="Chen Wei"), _view(entries), limit=5)
    assert sorted(_ids(hits)) == ["allergy", "clinic"]
    assert all(hit.reasons == (MatchReason.LEXICAL,) for hit in hits)
    assert {hit.version for hit in hits} == {entry_version(clinic), entry_version(allergy)}
    # the words alone cannot tell the two apart: the ranking falls through to a documented key
    assert hits[0].score == hits[1].score
    # the earlier fact comes first, not the alphabetically smaller ID
    assert _ids(hits) == ["clinic", "allergy"]
    # what each fact was committed with survives the match: no merged ID, no borrowed confidence
    assert {entries[entry_id].confidence for entry_id in _ids(hits)} == {0.9, 0.4}
    assert not any(hasattr(hit, "confidence") for hit in hits)


def test_the_limit_bounds_the_candidates_the_search_discovered() -> None:
    entries: Entries = {}
    for n in range(5):
        add(entries, core_actor(when=at(n / 10)), entry_id=f"e{n}", text="shared word here")
    view = _view(entries)
    hits = search_entries(EntryQuery(text="shared"), view, limit=2)
    assert len(hits) == 2
    assert all(hit.reasons == (MatchReason.LEXICAL,) for hit in hits)


def test_the_same_request_gives_the_same_order_whatever_the_mapping_order() -> None:
    entries: Entries = {}
    for n in range(4):
        add(entries, core_actor(when=at(n / 10)), entry_id=f"e{n}", text="shared word here")
    forward = _view(entries)
    backward = _view(dict(reversed(list(entries.items()))))
    query = EntryQuery(text="shared")
    assert _ids(search_entries(query, forward, limit=4)) == _ids(
        search_entries(query, backward, limit=4)
    )


def test_an_empty_query_asks_for_nothing() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    assert search_entries(EntryQuery(), _view(entries), limit=5) == ()


def test_a_limit_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="negative"):
        search_entries(EntryQuery(text="weight"), _view({}), limit=-1)


def test_a_named_entry_outranks_a_candidate_the_words_found() -> None:
    entries: Entries = {}
    add(entries, core_actor(when=at(1)), entry_id="candidate", text="weight trend")
    named = add(entries, core_actor(), entry_id="named", text="weight goal")
    query = EntryQuery(text="weight", entry_refs=("named",))
    hits = search_entries(query, _view(entries), limit=5)
    assert _ids(hits) == ["named", "candidate"]
    assert hits[0].strongest is MatchReason.ENTRY_ID
    assert hits[1].strongest is MatchReason.LEXICAL
    assert entry_version(named) == hits[0].version


def test_open_work_titles_are_a_signal_too() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Something unrelated")
    view = _view(entries, open_work={"a": _work("c1", "Marathon signup")})
    hits = search_entries(EntryQuery(text="marathon"), view, limit=5)
    assert _ids(hits) == ["a"]
    assert hits[0].reasons == (MatchReason.LEXICAL,)


def test_a_link_root_is_not_returned_as_its_own_neighbour() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="b", text="Sleeps at 23:00")
    add(
        entries,
        core_actor(),
        entry_id="a",
        text="Weight 78.4 kg",
        links=(Link(kind=LinkKind.ABOUT, to="b"),),
    )
    hits = search_entries(EntryQuery(link_roots=("a",)), _view(entries), limit=5)
    assert _ids(hits) == ["b"]


def test_a_short_work_title_shares_no_words() -> None:
    """A word under three characters is not a signal; the ranking does not invent one."""
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Something unrelated")
    view = _view(entries, open_work={"a": _work("c1", "Go")})
    assert search_entries(EntryQuery(text="go"), view, limit=5) == ()


def test_the_third_tier_shares_one_rank_between_its_sources() -> None:
    """A link, open work and the gate's selection are one step of the priority, not three."""
    entries: Entries = {}
    add(entries, core_actor(when=at(0.1)), entry_id="linked", text="One")
    add(entries, core_actor(when=at(0.2)), entry_id="worked", text="Two")
    add(entries, core_actor(when=at(0.3)), entry_id="gated", text="Three")
    add(
        entries,
        core_actor(when=at(0)),
        entry_id="root",
        text="Four",
        links=(Link(kind=LinkKind.ABOUT, to="linked"),),
    )
    view = _view(entries, open_work={"worked": _work("c1", "Send it")})
    query = EntryQuery(link_roots=("root",), work_refs=("c1",), gate_ids=("gated",))
    hits = search_entries(query, view, limit=5)
    assert _ids(hits) == ["linked", "worked", "gated"]
    assert [hit.strongest for hit in hits] == [
        MatchReason.LINK,
        MatchReason.OPEN_WORK,
        MatchReason.GATE_SELECTED,
    ]
    assert all(hit.score is None for hit in hits)


def test_one_entry_named_three_ways_is_one_hit_carrying_every_reason() -> None:
    """ID08: an exact ref, a handle and a link can name the same entry in one query.

    Deduplicating at the hit is what makes the ask read and render the body once: a second hit
    would be a second entry to expand and a second line to charge for. The reasons survive the
    merge in the ranking's own order, so a reader can still tell why the entry was reachable.
    """
    entries: Entries = {}
    held = add(
        entries,
        app_actor("health"),
        entry_id="a",
        text="Weight 78.4 kg",
        origin=Origin.APP,
        source_app="health",
    )
    add(
        entries,
        core_actor(),
        entry_id="root",
        text="Woke by a health event",
        links=(Link(kind=LinkKind.ABOUT, to="a"),),
    )
    entries["a"] = with_handle(held, Handle(app="health", item_id="g1", event_id="ev1", seen_at=T0))

    query = EntryQuery(entry_refs=("a",), item_refs=(("health", "g1"),), link_roots=("root",))
    hits = search_entries(query, _view(entries), limit=5)

    assert _ids(hits) == ["a"], "three ways to name one entry are still one hit"
    assert hits[0].reasons == (MatchReason.ENTRY_ID, MatchReason.HANDLE, MatchReason.LINK)
    assert hits[0].strongest is MatchReason.ENTRY_ID
    assert hits[0].version == entry_version(entries["a"]), "one hit carries the text at one version"
