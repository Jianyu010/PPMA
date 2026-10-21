"""#961: a near-miss entry id is repaired before an intake verb applies.

A model sometimes names an existing entry id that is almost right (a trailing ``:1``, a different
case, or one character off). The repair is deterministic and keeps the user's words instead of
dropping the whole application.
"""

from ppma.core.ingestor.applying import Pending, apply_all
from ppma.core.ingestor.entry_ids import repair_id
from ppma.core.surface.categories import BUILTIN_CATEGORIES, by_name
from ppma.core.surface.entry import Entries, Link, LinkKind, Tier
from ppma.core.surface.verb_types import ExtractRecord, VerbApplication
from ppma.core.surface.verbs import BUILTIN_VERBS
from tests.core.ingestor.helpers import entry
from tests.core.surface.helpers import core_actor, counter_ids

VERBS = {verb.name: verb for verb in BUILTIN_VERBS}
CATEGORIES = by_name(BUILTIN_CATEGORIES)

REAL = "01M5AD6Q6W1Q8B410KMABAP5EG"
OTHER = "01M59PCMH8QK6FBVRF1TN5PATF"


def _near(text: str = REAL) -> str:
    """``text`` with one character inserted: a single-edit near miss."""
    return text[:4] + "X" + text[4:]


# ---------------------------------------------------------------- repair_id


def test_repair_id_exact_is_none() -> None:
    assert repair_id(REAL, (REAL,)) is None


def test_repair_id_trailing_suffix_is_repaired() -> None:
    assert repair_id(f"{REAL}:1", (REAL,)) == REAL


def test_repair_id_lowercase_is_repaired() -> None:
    assert repair_id(REAL.lower(), (REAL,)) == REAL


def test_repair_id_one_inserted_char_is_repaired() -> None:
    assert repair_id(_near(), (REAL,)) == REAL


def test_repair_id_one_substituted_char_is_repaired() -> None:
    damaged = REAL[:4] + ("X" if REAL[4] != "X" else "Y") + REAL[5:]
    assert repair_id(damaged, (REAL,)) == REAL


def test_repair_id_distance_three_is_none() -> None:
    assert repair_id(REAL[:4] + "XYZ" + REAL[4:], (REAL,)) is None


def test_repair_id_ambiguous_is_none() -> None:
    assert repair_id("01MABCZEFGH", ("01MABCXEFGH", "01MABCYEFGH")) is None


# ---------------------------------------------------------------- apply_all


def test_apply_all_repairs_a_near_miss_entry_id() -> None:
    near = _near()
    entries: Entries = {REAL: entry(REAL)}
    pending = [
        Pending(
            core_actor(),
            VerbApplication(verb="reinforce", args={"entry": near}, reason="more evidence"),
            (),
        )
    ]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert [applied.changed for applied in outcome.applied] == [(REAL,)]
    assert outcome.relied_on == (REAL,)
    assert f"repaired entry id '{near}' to '{REAL}'" in outcome.applied[0].reason


def test_apply_all_repairs_a_near_miss_link() -> None:
    near = f"{REAL}:1"
    entries: Entries = {REAL: entry(REAL)}
    records = (ExtractRecord(category="fact", text="A new fact"),)
    pending = [
        Pending(
            core_actor(),
            VerbApplication(
                verb="observe",
                args={"record": 0, "confidence": 0.5, "links": [{"kind": "about", "to": near}]},
                reason="new",
            ),
            records,
        )
    ]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert len(outcome.applied) == 1
    created = outcome.applied[0].created[0]
    assert entries[created].links == (Link(kind=LinkKind.ABOUT, to=REAL),)
    assert f"repaired entry id '{near}' to '{REAL}'" in outcome.applied[0].reason


def test_apply_all_leaves_an_ambiguous_near_miss_dropped() -> None:
    left, right, near = "01MABCXEFGH", "01MABCYEFGH", "01MABCZEFGH"
    entries: Entries = {left: entry(left), right: entry(right)}
    pending = [
        Pending(
            core_actor(),
            VerbApplication(verb="reinforce", args={"entry": near}, reason="more"),
            (),
        )
    ]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert outcome.applied == ()
    assert len(outcome.dropped) == 1
    assert "unknown entry" in outcome.dropped[0].reason


def test_apply_all_names_a_repair_when_the_application_is_still_dropped() -> None:
    near = _near()
    entries: Entries = {REAL: entry(REAL)}
    pending = [
        Pending(
            core_actor(),
            VerbApplication(verb="resolve", args={"entry": REAL, "reason": "done"}),
            (),
        ),
        Pending(
            core_actor(),
            VerbApplication(verb="reinforce", args={"entry": near}, reason="more"),
            (),
        ),
    ]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert len(outcome.applied) == 1
    assert len(outcome.dropped) == 1
    assert "retired" in outcome.dropped[0].reason
    assert f"repaired entry id '{near}' to '{REAL}'" in outcome.dropped[0].reason


def test_repair_id_is_not_confused_by_an_unknown_id() -> None:
    assert repair_id("99ZZZZZZZZZZZZZZZZZZZZZZZZZ", (REAL, OTHER)) is None


def test_repair_id_does_not_cut_a_spliced_id_at_its_colon() -> None:
    assert repair_id(f"{OTHER}:{REAL}", (OTHER,)) is None


def test_repair_id_treats_a_colon_inside_an_id_as_one_edit() -> None:
    assert repair_id(REAL[:5] + ":" + REAL[5:], (REAL,)) == REAL


def test_apply_all_leaves_a_redirect_target_from_this_batch_alone() -> None:
    """A Core-chosen redirect target is not the model's id: it is never repaired (#961 F2)."""
    data = {"subject": "user", "relation": "tennis partner", "object": "Alex"}
    entries: Entries = {"e0002": entry("e0002", tier=Tier.PROFILE)}
    records = (ExtractRecord(category="relation", text="Alex is a tennis partner", data=data),)
    observe = VerbApplication(
        verb="observe", args={"record": 0, "confidence": 0.9, "tier": "profile"}, reason="new"
    )
    pending = [Pending(core_actor(), observe, records), Pending(core_actor(), observe, records)]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert [applied.verb for applied in outcome.applied] == ["observe", "reinforce"]
    assert outcome.applied[1].changed == ("e0001",)
    assert "repaired" not in outcome.applied[1].reason


def test_repair_id_matches_a_lowercase_stored_id_by_case() -> None:
    assert repair_id(f" {REAL}:2 ", (REAL.lower(),)) == REAL.lower()


def test_repair_id_matches_a_lowercase_stored_id_within_distance() -> None:
    assert repair_id(_near(), (REAL.lower(),)) == REAL.lower()


def test_repair_id_two_ids_equal_up_to_case_is_none() -> None:
    assert repair_id(f"{REAL}:1", (REAL.lower(), REAL.title())) is None


def test_apply_all_names_no_repair_a_redirect_discarded() -> None:
    """A redirected observe keeps only its record: its repaired link is named nowhere (#961 F4)."""
    data = {"subject": "user", "relation": "tennis partner", "object": "Alex"}
    entries: Entries = {
        "r1": entry("r1", category="relation", data=data, tier=Tier.PROFILE),
        REAL: entry(REAL),
    }
    records = (ExtractRecord(category="relation", text="Alex is a tennis partner", data=data),)
    observe = VerbApplication(
        verb="observe",
        args={"record": 0, "confidence": 0.9, "links": [{"kind": "about", "to": _near()}]},
        reason="again",
    )
    pending = [Pending(core_actor(), observe, records)]
    outcome = apply_all(entries, pending, verbs=VERBS, categories=CATEGORIES, ids=counter_ids())
    assert [applied.verb for applied in outcome.applied] == ["reinforce"]
    assert outcome.applied[0].changed == ("r1",)
    assert "repaired" not in " | ".join(outcome.lines())
