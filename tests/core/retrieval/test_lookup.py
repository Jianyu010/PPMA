"""Lookup: a whitelist read of exactly the entries named (#1767 §5.2)."""

from ppma.core.ingestor.entry_ids import repair_id
from ppma.core.retrieval.lookup import lookup_entries, render_digest
from ppma.core.retrieval.search import search_entries
from ppma.core.retrieval.types import SEARCH_MAX_HITS, EntryQuery, EntryView, entry_version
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


def test_a_missing_id_is_not_repaired_to_the_record_one_edit_away() -> None:
    """ID06: a near-miss id is missing, not silently the record it almost spells.

    This module promises lookup "never searches again for something similar", and the one place in
    the Core that does repair a near miss is ``repair_id`` - a trailing ``:1``, a different case,
    one substituted character - which intake uses because the user's words must not be lost to a
    typo. Applied here, that same reasoning would hand a decision a plausible-looking entry it
    never named. The row therefore asks for a *very similar record* to be present and still
    unread: with two unrelated entries a repair-based lookup passes by accident, because
    ``repair_id`` finds nothing within its distance and returns ``None`` either way.
    """
    entries: Entries = {}
    add(entries, core_actor(), entry_id="plan-v2", text="Runs on Thursdays")

    # The premise: each of these really is the single readable record, one edit away. If this stops
    # holding, the test below would pass for the wrong reason.
    assert repair_id("plan-v3", entries) == "plan-v2", "a substituted character is repairable"
    assert repair_id("plan-v2:1", entries) == "plan-v2", "a trailing counter is repairable"
    assert repair_id("Plan-V2", entries) == "plan-v2", "a case difference is repairable"

    bundle = lookup_entries(["plan-v3", "plan-v2:1", "Plan-V2"], _view(entries))

    assert bundle.entry_ids == (), "an id the view does not hold reads nothing, however close"
    assert bundle.missing == ("plan-v3", "plan-v2:1", "Plan-V2"), (
        "each is reported missing, in the order it was named"
    )
    assert bundle.not_allowed == (), "a near miss is absent, not withheld"
    assert bundle.render_digests == {}, "and nothing was digested, so nothing was read"


def test_a_full_page_of_candidates_expands_only_the_two_the_decision_asked_for() -> None:
    """ID12, the half lookup owns: it reads what it was given, not the rest of a full page.

    The row asks that a search finding twenty candidates cost only the two a decision needs, and
    splits into two statements that do not live at the same layer. This is the first: ``lookup``
    renders the ids it is handed and nothing else. The search cap is ``SEARCH_MAX_HITS``, so twenty
    is one full page, and the tempting way to break this half is to top the block up from the view
    already in hand until a top-k or a token quota is full - a padding a two-entry fixture cannot
    tell from a correct read, because there "the rest of the page" is one entry.

    The second half is not this test's to assert, and it is not asserted here: how many candidates
    a *reading* expands is ``reading._candidates``/``_expand``'s decision, taken under
    ``DETAILS_TOKENS``, and whether it expands few enough is measured in the Stage A row map's
    ID12 row rather than restated as a passing test.
    """
    entries: Entries = {}
    for index in range(SEARCH_MAX_HITS):
        add(
            entries,
            core_actor(),
            entry_id=f"note-{index:02d}",
            text=f"Garden note {index} ties up the trellis",
        )
    view = _view(entries)

    # The premise: the search really found one full page, each candidate named by id and version.
    hits = search_entries(EntryQuery(text="trellis"), view, limit=SEARCH_MAX_HITS)
    assert len(hits) == SEARCH_MAX_HITS, "the row's scenario is a full page, not a handful"
    assert len({hit.entry_id for hit in hits}) == SEARCH_MAX_HITS, "and twenty distinct candidates"

    chosen = (hits[0].entry_id, hits[1].entry_id)
    bundle = lookup_entries(chosen, view)

    assert bundle.entry_ids == chosen, "the two it was given, in the order it was given them"
    assert bundle.render_digests == {
        entry_id: render_digest(view.entries[entry_id], view) for entry_id in chosen
    }, "the block is exactly the text of those two, digested as it renders"

    unread = {
        render_digest(entry, view)
        for entry_id, entry in view.entries.items()
        if entry_id not in chosen
    }
    assert len(unread) == SEARCH_MAX_HITS - 2
    assert not unread & set(bundle.render_digests.values()), (
        "no un-chosen candidate's text reached the block, so none of them was read"
    )
