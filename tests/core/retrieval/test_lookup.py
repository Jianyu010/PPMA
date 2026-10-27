"""Lookup: a whitelist read of exactly the entries named (#1767 §5.2)."""

from ppma.core.retrieval.lookup import lookup_entries, render_digest
from ppma.core.retrieval.types import EntryView, entry_version
from ppma.core.surface.entry import Claim, Entries
from tests.core.surface.helpers import add, core_actor


def _view(entries: Entries, *, unreadable: dict[str, str] | None = None) -> EntryView:
    return EntryView(space="me", version=3, entries=entries, unreadable=dict(unreadable or {}))


def _space() -> Entries:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a", text="Weight 78.4 kg")
    add(entries, core_actor(), entry_id="b", text="Sleeps at 23:00")
    return entries


def test_the_entries_come_back_in_the_requested_order() -> None:
    entries = _space()
    bundle = lookup_entries(["b", "a"], _view(entries))
    assert bundle.entry_ids == ("b", "a")
    assert bundle.versions() == {"b": entry_version(entries["b"]), "a": entry_version(entries["a"])}


def test_a_repeated_id_is_read_once() -> None:
    bundle = lookup_entries(["a", "a", "b", "a"], _view(_space()))
    assert bundle.entry_ids == ("a", "b")


def test_an_absent_id_is_reported_and_the_others_still_come_back() -> None:
    bundle = lookup_entries(["a", "gone"], _view(_space()))
    assert bundle.entry_ids == ("a",)
    assert bundle.missing == ("gone",)
    assert bundle.not_allowed == ()
    assert bundle.stale == ()


def test_an_entry_the_view_may_not_read_is_not_allowed_rather_than_missing() -> None:
    view = _view(_space(), unreadable={"secret": "another space"})
    bundle = lookup_entries(["secret", "gone"], view)
    assert bundle.entry_ids == ()
    assert bundle.not_allowed == ("secret",)
    assert bundle.missing == ("gone",)


def test_a_version_that_still_matches_is_not_stale() -> None:
    entries = _space()
    expected = {"a": entry_version(entries["a"])}
    bundle = lookup_entries(["a"], _view(entries), expected_versions=expected)
    assert bundle.stale == ()
    assert bundle.entry_ids == ("a",)


def test_a_version_that_moved_is_stale_and_the_current_text_comes_back() -> None:
    entries = _space()
    bundle = lookup_entries(["a"], _view(entries), expected_versions={"a": 1})
    assert bundle.stale == ("a",)
    assert bundle.entry_ids == ("a",)
    assert bundle.entries[0].claim.text == "Weight 78.4 kg"


def test_without_expected_versions_nothing_is_judged_stale() -> None:
    bundle = lookup_entries(["a"], _view(_space()))
    assert bundle.stale == ()


def test_every_returned_entry_carries_a_digest_of_its_rendered_text() -> None:
    entries = _space()
    bundle = lookup_entries(["a", "gone"], _view(entries))
    assert set(bundle.render_digests) == {"a"}
    assert len(bundle.render_digests["a"]) == 32


def test_the_same_entry_renders_to_the_same_digest() -> None:
    entries = _space()
    first = lookup_entries(["a"], _view(entries)).render_digests["a"]
    second = lookup_entries(["a"], _view(entries)).render_digests["a"]
    assert first == second
    assert first == render_digest(entries["a"], _view(entries))


def test_a_changed_claim_changes_the_digest() -> None:
    entries = _space()
    before = lookup_entries(["a"], _view(entries)).render_digests["a"]
    changed = entries["a"].model_copy(update={"claim": Claim(text="Weight 77.1 kg", data={})})
    after = render_digest(changed, _view(entries))
    assert before != after


def test_an_empty_request_reads_nothing() -> None:
    bundle = lookup_entries([], _view(_space()))
    assert bundle.entry_ids == ()
    assert bundle.render_digests == {}
    assert bundle.missing == ()
    assert bundle.not_allowed == ()
    assert bundle.stale == ()
