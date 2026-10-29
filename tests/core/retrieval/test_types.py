"""Retrieval's internal boundary types: versions, queries, hits, details, read coverage (#1767)."""

import calendar
from datetime import UTC, datetime

from ppma.core.retrieval.types import (
    MAX_LINK_HOPS,
    OPTIONAL_PREFETCH_TOP_K,
    SEARCH_MAX_HITS,
    DetailsBundle,
    EntryHit,
    EntryQuery,
    EntryView,
    MatchReason,
    ReadCoverage,
    entry_version,
)
from ppma.core.surface.entry import Entries, LinkKind
from ppma.core.surface.menu import MENU_FORMAT, PREVIEW_CHARS
from ppma.core.surface.primitives import add_evidence, add_link
from tests.core.surface.helpers import T0, add, app_actor, at, core_actor


def _entries() -> Entries:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="b", text="Weight 78.4 kg")
    add(entries, core_actor(), entry_id="a", text="Sleeps at 23:00")
    add(entries, core_actor(when=at(1)), entry_id="0", text="Created later")
    return entries


def _view(entries: Entries) -> EntryView:
    return EntryView(space="me", version=7, entries=entries)


def test_a_version_is_its_last_change_in_whole_microseconds() -> None:
    entries: Entries = {}
    entry = add(entries, core_actor(), text="Weight 78.4 kg")
    expected = calendar.timegm(T0.utctimetuple()) * 1_000_000
    assert entry_version(entry) == expected
    assert isinstance(entry_version(entry), int)


def test_a_version_keeps_microseconds_that_a_float_would_lose() -> None:
    when = datetime(2026, 10, 13, 6, 0, 0, 1, tzinfo=UTC)
    entries: Entries = {}
    entry = add(entries, core_actor(when=when), text="One microsecond past the hour")
    whole_hour = calendar.timegm(when.utctimetuple()) * 1_000_000
    assert entry_version(entry) - whole_hour == 1


def test_a_version_is_stable_until_the_entry_changes() -> None:
    entries = _entries()
    entry = entries["a"]
    assert entry_version(entry) == entry_version(entry)


def test_a_version_advances_when_the_entry_changes() -> None:
    entries = _entries()
    before = entry_version(entries["a"])
    add_link(entries, core_actor(when=at(2)), "a", LinkKind.ABOUT, "b")
    assert entry_version(entries["a"]) > before


def test_new_evidence_alone_does_not_advance_a_version() -> None:
    """Evidence stamps ``last_seen``; the entry's own content did not move, so no read is stale."""
    entries = _entries()
    before = entry_version(entries["a"])
    add_evidence(entries, app_actor("health", when=at(2)), "a", "Second weigh-in")
    assert entry_version(entries["a"]) == before
    assert entries["a"].evidence_count == 1


def test_two_entries_created_at_one_time_share_a_version() -> None:
    entries: Entries = {}
    first = add(entries, core_actor(), entry_id="x", text="one")
    second = add(entries, core_actor(), entry_id="y", text="two")
    assert entry_version(first) == entry_version(second)


def test_a_query_with_nothing_in_it_is_empty() -> None:
    assert EntryQuery().empty is True
    assert EntryQuery(text="   ").empty is True


def test_any_kind_of_reference_makes_a_query_non_empty() -> None:
    assert EntryQuery(text="running").empty is False
    assert EntryQuery(entry_refs=("a",)).empty is False
    assert EntryQuery(item_refs=(("health", "g1"),)).empty is False
    assert EntryQuery(link_roots=("a",)).empty is False


def test_a_view_finds_only_what_it_may_read() -> None:
    entries = _entries()
    view = _view(entries)
    assert view.find("a") is entries["a"]
    assert view.find("absent") is None


def test_a_view_lists_its_entries_by_creation_then_id() -> None:
    view = _view(_entries())
    assert [entry.entry_id for entry in view.menu()] == ["a", "b", "0"]


def test_open_work_of_an_entry_without_any_is_empty() -> None:
    view = _view(_entries())
    assert view.open_work_of("a") == ()


def test_reasons_are_ordered_by_the_four_step_priority() -> None:
    """#1767 §5.1: an exact id, then an app's item, then a context, then lexical closeness."""
    assert [reason.value for reason in MatchReason] == [
        "entry_id",
        "handle",
        "link",
        "open_work",
        "gate_selected",
        "lexical",
    ]


def test_a_hit_names_its_strongest_reason_and_carries_no_text() -> None:
    hit = EntryHit(entry_id="a", version=1, reasons=(MatchReason.ENTRY_ID, MatchReason.LEXICAL))
    assert hit.strongest is MatchReason.ENTRY_ID
    assert not hasattr(hit, "text")


def test_a_deduped_details_bundle_keeps_request_order_and_versions() -> None:
    entries = _entries()
    bundle = DetailsBundle(entries=(entries["b"], entries["a"]))
    assert bundle.entry_ids == ("b", "a")
    assert bundle.versions() == {"b": entry_version(entries["b"]), "a": entry_version(entries["a"])}


def test_a_details_bundle_keeps_its_refusals_apart() -> None:
    bundle = DetailsBundle(missing=("gone",), not_allowed=("secret",), stale=("old",))
    assert bundle.entry_ids == ()
    assert bundle.missing == ("gone",)
    assert bundle.not_allowed == ("secret",)
    assert bundle.stale == ("old",)


def test_read_in_full_is_false_for_a_menu_line_only() -> None:
    coverage = ReadCoverage(space="me", format_version=MENU_FORMAT, menu_versions={"a": 1})
    assert coverage.read_in_full("a") is False
    assert coverage.covers("a", 1) is False


def test_a_full_read_covers_the_entry_at_the_version_read() -> None:
    coverage = ReadCoverage(space="me", format_version=MENU_FORMAT, full_versions={"a": 4})
    assert coverage.read_in_full("a") is True
    assert coverage.covers("a", 4) is True
    assert coverage.covers("a", 5) is False


def test_a_reduction_takes_the_full_coverage_with_it_and_keeps_the_menu_line() -> None:
    coverage = ReadCoverage(
        space="me",
        format_version=MENU_FORMAT,
        menu_versions={"a": 1, "b": 2},
        full_versions={"a": 1},
        full_render_digests={"a": "digest-a"},
    )
    reduced = coverage.without(["a"])
    assert reduced.read_in_full("a") is False
    assert reduced.menu_versions == {"b": 2}
    assert reduced.full_render_digests == {}
    assert reduced.space == "me"
    assert reduced.format_version == MENU_FORMAT


def test_a_reduction_naming_nothing_keeps_everything() -> None:
    coverage = ReadCoverage(space="me", format_version=MENU_FORMAT, full_versions={"a": 1})
    assert coverage.without([]) == coverage


def test_the_initial_limits_are_the_ones_the_handoff_chose() -> None:
    assert SEARCH_MAX_HITS == 20
    assert OPTIONAL_PREFETCH_TOP_K == 3
    assert MAX_LINK_HOPS == 1
    assert PREVIEW_CHARS == 100
