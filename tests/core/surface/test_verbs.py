"""Every built-in verb through ``apply_verb``: the happy path and a dropped application."""

from collections.abc import Callable, Mapping, Sequence

import pytest

from ppma.core.surface.categories import BUILTIN_CATEGORIES, Category, by_name
from ppma.core.surface.entry import Entries, JsonValue, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verbs import (
    BUILTIN_VERBS,
    PRIMITIVES,
    Applied,
    ArgSpec,
    Dropped,
    Effect,
    ExtractRecord,
    Verb,
    VerbApplication,
    apply_verb,
    render_verbs,
)
from tests.core.surface.helpers import (
    add,
    app_actor,
    app_entry,
    at,
    core_actor,
    counter_ids,
    user_actor,
    user_entry,
)

VERBS = {verb.name: verb for verb in BUILTIN_VERBS}
CATEGORIES = by_name(BUILTIN_CATEGORIES)
MEAL = ExtractRecord(
    category="episode", text="Lunch of 1200 kcal", data={"kcal": 1200}, asserted=False
)
GOAL = ExtractRecord(category="goal", text="70 kg by Dec 31", data={"target": 70}, asserted=True)


def apply(
    entries: Entries,
    name: str,
    args: Mapping[str, JsonValue],
    *,
    actor: Actor | None = None,
    records: Sequence[ExtractRecord] = (),
    reason: str = "",
    ids: Callable[[], str] | None = None,
    categories: Mapping[str, Category] | None = CATEGORIES,
) -> Applied | Dropped:
    application = VerbApplication(verb=name, args=dict(args), reason=reason)
    return apply_verb(
        entries,
        actor or app_actor("diet"),
        VERBS[name],
        application,
        records=records,
        ids=ids or counter_ids("n"),
        categories=categories,
    )


def applied(result: Applied | Dropped) -> Applied:
    assert isinstance(result, Applied), result
    return result


def dropped(result: Applied | Dropped) -> Dropped:
    assert isinstance(result, Dropped), result
    return result


# ---------------------------------------------------------------- observe


def test_observe_creates_an_entry_from_the_record_with_its_evidence() -> None:
    entries: Entries = {}
    result = applied(apply(entries, "observe", {"record": 0, "confidence": 0.6}, records=[MEAL]))
    assert result.created == ("n0001",)
    assert result.changed == ()
    entry = entries["n0001"]
    assert entry.category == "episode"
    assert entry.claim.text == MEAL.text
    assert entry.claim.data == {"kcal": 1200}
    assert (entry.origin, entry.source_app, entry.confidence) == (Origin.EXTRACTED, None, 0.6)
    assert entry.tier is Tier.SITUATION
    assert len(entry.evidence) == 1
    assert entry.evidence[0].event_id == "ev1"
    assert entry.evidence[0].summary == MEAL.text


def test_observe_of_an_asserted_record_is_the_apps_own_entry() -> None:
    entries: Entries = {}
    applied(
        apply(
            entries,
            "observe",
            {"record": 0, "confidence": 0.4},
            actor=app_actor("health"),
            records=[GOAL],
        )
    )
    entry = entries["n0001"]
    assert (entry.origin, entry.source_app, entry.confidence) == (Origin.APP, "health", 1.0)
    assert entry.tier is Tier.PROFILE  # the goal category's default


def test_observe_from_a_user_event_is_the_users_entry() -> None:
    entries: Entries = {}
    applied(
        apply(
            entries, "observe", {"record": 0, "confidence": 0.4}, actor=user_actor(), records=[MEAL]
        )
    )
    assert (entries["n0001"].origin, entries["n0001"].confidence) == (Origin.USER, 1.0)


def test_observe_takes_the_models_overrides() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="g")
    args: dict[str, JsonValue] = {
        "record": 0,
        "confidence": 0.9,
        "category": "fact",
        "text": "Lunch was over target",
        "data": {"over_by": 400},
        "tier": "profile",
        "tier_reason": "recurring",
        "links": [{"kind": "about", "to": "g"}],
    }
    applied(apply(entries, "observe", args, records=[MEAL]))
    entry = entries["n0001"]
    assert entry.category == "fact"
    assert entry.claim.text == "Lunch was over target"
    assert entry.claim.data == {"over_by": 400}
    assert (entry.tier, entry.tier_reason) == (Tier.PROFILE, "recurring")
    assert entry.links == (Link(kind=LinkKind.ABOUT, to="g"),)


def test_observe_until_and_fact_defaults_to_situation() -> None:
    entries: Entries = {}
    args: dict[str, JsonValue] = {
        "record": 0,
        "confidence": 0.5,
        "category": "fact",
        "until": "2026-10-14T10:00:00+02:00",
    }
    applied(apply(entries, "observe", args, records=[MEAL]))
    assert entries["n0001"].tier is Tier.SITUATION
    assert entries["n0001"].until == at(26)


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ({"confidence": 0.5}, "missing required arg 'record'"),
        ({"record": 3, "confidence": 0.5}, "not in RECORDS"),
        ({"record": True, "confidence": 0.5}, "record index"),
        ({"record": 0}, "missing required arg 'confidence'"),
        ({"record": 0, "confidence": "high"}, "expected a number"),
        ({"record": 0, "confidence": 1.5}, "outside [0, 1]"),
        ({"record": 0, "confidence": 0.5, "category": "mood"}, "unknown category"),
        ({"record": 0, "confidence": 0.5, "tier": "ltm"}, "expected profile or situation"),
        ({"record": 0, "confidence": 0.5, "until": "2026-10-14T10:00:00"}, "needs a timezone"),
        ({"record": 0, "confidence": 0.5, "until": "tomorrow"}, "ISO 8601"),
        ({"record": 0, "confidence": 0.5, "links": [{"kind": "near", "to": "g"}]}, "link kind"),
        (
            {"record": 0, "confidence": 0.5, "tier": "profile", "until": "2026-10-14T10:00:00Z"},
            "until",
        ),
    ],
)
def test_observe_is_dropped_and_leaves_entries_untouched(
    args: dict[str, JsonValue], fragment: str
) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="g")
    before = dict(entries)
    result = dropped(apply(entries, "observe", args, records=[MEAL]))
    assert result.verb == "observe"
    assert fragment in result.reason
    assert entries == before


def test_observe_ignores_a_link_to_an_unknown_entry() -> None:
    """#764: a model's bogus link target must not sink the whole observation."""
    entries: Entries = {}
    add(entries, core_actor(), entry_id="g")
    args: dict[str, JsonValue] = {
        "record": 0,
        "confidence": 0.5,
        "category": "fact",
        "links": [{"kind": "about", "to": "ghost"}],
    }
    result = applied(apply(entries, "observe", args, records=[MEAL]))
    entry = entries["n0001"]
    assert entry.claim.text == MEAL.text
    assert entry.links == ()
    assert "ignored link to unknown entry 'ghost'" in result.reason


def test_without_categories_the_category_is_not_checked_and_tier_is_situation() -> None:
    entries: Entries = {}
    args: dict[str, JsonValue] = {"record": 0, "confidence": 0.5, "category": "mood"}
    applied(apply(entries, "observe", args, records=[MEAL], categories=None))
    assert (entries["n0001"].category, entries["n0001"].tier) == ("mood", Tier.SITUATION)


# ---------------------------------------------------------------- reinforce


def test_reinforce_adds_evidence_and_optionally_confidence_and_until() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x", confidence=0.4)
    result = applied(apply(entries, "reinforce", {"entry": "x"}, reason="same lunch again"))
    assert result.changed == ("x",)
    assert result.created == ()
    assert entries["x"].evidence[-1].summary == "same lunch again"
    assert entries["x"].confidence == 0.4
    applied(apply(entries, "reinforce", {"entry": "x", "record": 0}, records=[MEAL]))
    assert entries["x"].evidence[-1].summary == MEAL.text
    args: dict[str, JsonValue] = {
        "entry": "x",
        "summary": "a third time",
        "confidence": 0.7,
        "until": "2026-10-15T06:00:00Z",
    }
    applied(apply(entries, "reinforce", args))
    assert entries["x"].evidence[-1].summary == "a third time"
    assert entries["x"].confidence == 0.7
    assert entries["x"].until == at(48)
    assert len(entries["x"].evidence) == 3


def test_reinforce_is_dropped_on_a_retired_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x")
    applied(apply(entries, "resolve", {"entry": "x", "reason": "done"}))
    result = dropped(apply(entries, "reinforce", {"entry": "x"}))
    assert "retired" in result.reason


def test_reinforce_with_confidence_on_another_apps_entry_is_dropped_whole() -> None:
    entries: Entries = {}
    app_entry(entries, "health")
    before = dict(entries)
    result = dropped(apply(entries, "reinforce", {"entry": "g1", "confidence": 0.9}))
    assert "set_confidence" in result.reason
    assert "own record" in result.reason
    assert entries == before  # the evidence of the first effect was not kept either
    applied(apply(entries, "reinforce", {"entry": "g1"}, reason="goal confirmed"))
    assert len(entries["g1"].evidence) == 1


# ---------------------------------------------------------------- replace


def test_replace_overwrites_the_claim_in_place() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="w", data={"subject": "user", "kg": 78.4})
    applied(apply(entries, "replace", {"entry": "w", "text": "Weight 78.0 kg"}))
    assert entries["w"].claim.text == "Weight 78.0 kg"
    assert entries["w"].claim.data == {"subject": "user", "kg": 78.4}  # kept when not given
    assert entries["w"].evidence[-1].summary == "Weight 78.0 kg"
    args: dict[str, JsonValue] = {
        "entry": "w",
        "text": "Weight 77.6 kg",
        "data": {"kg": 77.6},
        "until": "2026-10-20T06:00:00Z",
    }
    applied(apply(entries, "replace", args))
    assert entries["w"].claim.data == {"kg": 77.6}
    assert entries["w"].until == at(7 * 24)
    applied(
        apply(
            entries,
            "replace",
            {"entry": "w", "text": "From the scale", "record": 0},
            records=[MEAL],
        )
    )
    assert entries["w"].claim.data == MEAL.data
    assert entries["w"].evidence[-1].summary == MEAL.text


def test_replace_is_dropped_on_a_profile_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="p", tier=Tier.PROFILE)
    result = dropped(apply(entries, "replace", {"entry": "p", "text": "new"}))
    assert "profile" in result.reason
    assert entries["p"].claim.text == "Weight 78.4 kg"


# ---------------------------------------------------------------- supersede


def test_supersede_creates_the_successor_and_retires_the_old_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="old", category="preference", tier=Tier.PROFILE)
    result = applied(
        apply(
            entries,
            "supersede",
            {"entry": "old", "text": "Prefers evening runs", "confidence": 0.6},
            reason="said so twice",
        )
    )
    assert (result.created, result.changed) == (("n0001",), ("old",))
    new, old = entries["n0001"], entries["old"]
    assert (new.category, new.tier, new.origin, new.confidence) == (
        "preference",
        Tier.PROFILE,
        Origin.INFERRED,
        0.6,
    )
    assert new.links == (Link(kind=LinkKind.DERIVED_FROM, to="old"),)
    assert new.evidence == ()
    assert not old.active
    assert (old.lifecycle.replaced_by, old.lifecycle.reason) == ("n0001", "said so twice")


def test_supersede_with_a_record_and_overrides() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="old", category="fact", tier=Tier.PROFILE)
    args: dict[str, JsonValue] = {
        "entry": "old",
        "text": "Now a goal",
        "confidence": 0.5,
        "category": "goal",
        "tier": "situation",
        "until": "2026-10-14T06:00:00Z",
        "record": 0,
    }
    applied(apply(entries, "supersede", args, actor=app_actor("health"), records=[GOAL]))
    new = entries["n0001"]
    assert (new.category, new.tier, new.until) == ("goal", Tier.SITUATION, at(24))
    assert (new.origin, new.source_app, new.confidence) == (Origin.APP, "health", 1.0)
    assert new.evidence[0].summary == GOAL.text
    assert entries["old"].lifecycle.reason == "superseded"


def test_supersede_of_another_apps_entry_is_dropped_whole() -> None:
    entries: Entries = {}
    app_entry(entries, "health")
    before = dict(entries)
    result = dropped(
        apply(entries, "supersede", {"entry": "g1", "text": "68 kg by Jan", "confidence": 0.9})
    )
    assert "retire" in result.reason
    assert "own record" in result.reason
    assert entries == before  # the created successor did not persist
    # Rule 10 (#1122): not even the user retires what the app still holds.
    result = dropped(
        apply(
            entries,
            "supersede",
            {"entry": "g1", "text": "68 kg by Jan", "confidence": 0.9},
            actor=user_actor(),
        )
    )
    assert "states what 'health' holds" in result.reason
    assert entries == before


# ---------------------------------------------------------------- contradict


def test_contradict_keeps_both_linked_both_ways() -> None:
    entries: Entries = {}
    user_entry(entries)
    result = applied(
        apply(
            entries,
            "contradict",
            {"entry": "u1", "text": "Ran in the evening all week", "confidence": 0.5, "record": 0},
            records=[MEAL],
        )
    )
    assert (result.created, result.changed) == (("n0001",), ("u1",))
    rival, user = entries["n0001"], entries["u1"]
    assert (rival.category, rival.tier, rival.origin) == (
        "preference",
        Tier.PROFILE,
        Origin.EXTRACTED,
    )
    assert rival.links == (Link(kind=LinkKind.CONTRADICTS, to="u1"),)
    assert user.links == (Link(kind=LinkKind.CONTRADICTS, to="n0001"),)
    assert user.active
    assert user.claim.text == "Prefers morning runs"
    assert rival.evidence[0].summary == MEAL.text


def test_contradict_is_dropped_on_a_retired_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x")
    applied(apply(entries, "deactivate", {"entry": "x", "reason": "gone"}))
    before = dict(entries)
    dropped(apply(entries, "contradict", {"entry": "x", "text": "no", "confidence": 0.5}))
    assert entries == before


# ---------------------------------------------------------------- promote


def test_promote_sets_confidence_and_optionally_the_tier() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x", confidence=0.3, until=at(24))
    applied(apply(entries, "promote", {"entry": "x", "confidence": 0.8}, reason="seen weekly"))
    assert (entries["x"].confidence, entries["x"].tier, entries["x"].until) == (
        0.8,
        Tier.SITUATION,
        at(24),
    )
    applied(
        apply(
            entries,
            "promote",
            {"entry": "x", "confidence": 0.9, "tier": "profile"},
            reason="lasting",
        )
    )
    assert (entries["x"].tier, entries["x"].tier_reason, entries["x"].until) == (
        Tier.PROFILE,
        "lasting",
        None,
    )
    applied(
        apply(
            entries,
            "promote",
            {"entry": "x", "confidence": 0.9, "tier": "situation", "reason": "this week only"},
        )
    )
    assert entries["x"].tier_reason == "this week only"


@pytest.mark.parametrize("confidence", [1.5, "high", None])
def test_promote_is_dropped_on_a_bad_confidence(confidence: JsonValue) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x", confidence=0.3)
    dropped(apply(entries, "promote", {"entry": "x", "confidence": confidence}))
    assert entries["x"].confidence == 0.3


# ---------------------------------------------------------------- link


def test_link_adds_a_typed_link_even_to_a_retired_entry() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a")
    add(entries, core_actor(), entry_id="b")
    applied(apply(entries, "resolve", {"entry": "b", "reason": "done"}))
    result = applied(apply(entries, "link", {"entry": "a", "kind": "about", "to": "b"}))
    assert result.changed == ("a",)
    assert entries["a"].links == (Link(kind=LinkKind.ABOUT, to="b"),)


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ({"entry": "a", "kind": "near", "to": "b"}, "link kind"),
        ({"entry": "a", "kind": "about", "to": "ghost"}, "exists:$to"),
        ({"entry": "ghost", "kind": "about", "to": "b"}, "active:$entry"),
        ({"entry": "a", "kind": "about"}, "missing required arg 'to'"),
        ({"entry": "a", "kind": "about", "to": "a"}, "itself"),
    ],
)
def test_link_is_dropped(args: dict[str, JsonValue], fragment: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a")
    add(entries, core_actor(), entry_id="b")
    before = dict(entries)
    assert fragment in dropped(apply(entries, "link", args)).reason
    assert entries == before


# ---------------------------------------------------------------- resolve, deactivate


@pytest.mark.parametrize("name", ["resolve", "deactivate"])
def test_resolve_and_deactivate_retire_with_the_reason(name: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x")
    result = applied(apply(entries, name, {"entry": "x", "reason": "settled"}))
    assert result.changed == ("x",)
    assert not entries["x"].active
    assert entries["x"].lifecycle.reason == "settled"
    assert entries["x"].lifecycle.replaced_by is None
    assert "retired" in dropped(apply(entries, name, {"entry": "x", "reason": "again"})).reason
    assert "missing required arg 'reason'" in dropped(apply(entries, name, {"entry": "x"})).reason


@pytest.mark.parametrize("name", ["resolve", "deactivate"])
def test_resolve_and_deactivate_respect_authority(name: str) -> None:
    entries: Entries = {}
    app_entry(entries, "health")
    dropped(apply(entries, name, {"entry": "g1", "reason": "gone"}, actor=app_actor("diet")))
    assert entries["g1"].active
    applied(apply(entries, name, {"entry": "g1", "reason": "gone"}, actor=app_actor("health")))
    assert not entries["g1"].active


# ---------------------------------------------------------------- the engine


def test_an_application_for_another_verb_is_dropped() -> None:
    entries: Entries = {}
    result = apply_verb(
        entries,
        core_actor(),
        VERBS["resolve"],
        VerbApplication(verb="deactivate", args={"entry": "x", "reason": "r"}),
        records=[],
        ids=counter_ids(),
    )
    assert isinstance(result, Dropped)
    assert result.verb == "deactivate"


def test_a_plugin_verb_binds_new_and_is_atomic() -> None:
    verb = Verb(
        name="health.flag",
        namespace="health",
        description="Flag a situation about an entry.",
        args=(
            ArgSpec(name="entry", type="entry_id", description="the entry"),
            ArgSpec(name="text", type="string", description="the flag"),
            ArgSpec(name="to", type="entry_id", required=False, description="another entry"),
        ),
        preconditions=("exists:$entry",),
        effects=(
            Effect(
                primitive="create_entry",
                args={
                    "category": "episode",
                    "text": "$text",
                    "confidence": 0.5,
                    "tier": "situation",
                },
            ),
            Effect(
                primitive="add_link", args={"entry_id": "$new", "kind": "about", "to": "$entry"}
            ),
            Effect(
                primitive="add_link",
                args={"entry_id": "$new", "kind": "part_of", "to": "$to"},
                when="$to",
            ),
        ),
    )
    entries: Entries = {}
    add(entries, core_actor(), entry_id="g")
    ids = counter_ids("f")
    ok = apply_verb(
        entries,
        app_actor("health"),
        verb,
        VerbApplication(verb="health.flag", args={"entry": "g", "text": "Drifting"}),
        records=[],
        ids=ids,
    )
    assert isinstance(ok, Applied)
    assert ok.created == ("f0001",)
    assert entries["f0001"].links == (Link(kind=LinkKind.ABOUT, to="g"),)
    assert entries["f0001"].origin is Origin.INFERRED
    before = dict(entries)
    bad = apply_verb(
        entries,
        app_actor("health"),
        verb,
        VerbApplication(verb="health.flag", args={"entry": "g", "text": "Again", "to": "ghost"}),
        records=[],
        ids=ids,
    )
    assert isinstance(bad, Dropped)
    assert "add_link" in bad.reason
    assert "ghost" in bad.reason
    assert entries == before


@pytest.mark.parametrize(
    ("verb", "fragment"),
    [
        (
            Verb(name="x.bad", description="d", effects=(Effect(primitive="delete_entry"),)),
            "unknown primitive",
        ),
        (
            Verb(name="x.bad", description="d", preconditions=("fresh:$e",), effects=()),
            "unknown precondition",
        ),
        (
            Verb(
                name="x.bad",
                description="d",
                args=(ArgSpec(name="e", type="entry_id", description="an entry"),),
                effects=(Effect(primitive="retire", args={"entry_id": "$e.nope", "reason": "r"}),),
            ),
            "no readable field",
        ),
    ],
)
def test_a_malformed_plugin_verb_is_dropped_not_raised(verb: Verb, fragment: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="e")
    result = apply_verb(
        entries,
        core_actor(),
        verb,
        VerbApplication(verb="x.bad", args={"e": "e"}),
        records=[],
        ids=counter_ids(),
    )
    assert isinstance(result, Dropped)
    assert fragment in result.reason
    assert set(entries) == {"e"}


def test_render_verbs_shows_names_args_and_preconditions_not_effects() -> None:
    rendered = render_verbs(BUILTIN_VERBS)
    assert [item["name"] for item in rendered] == [
        "observe",
        "reinforce",
        "replace",
        "supersede",
        "contradict",
        "promote",
        "link",
        "resolve",
        "deactivate",
    ]
    for item in rendered:
        assert set(item) == {"name", "description", "args", "preconditions"}
        assert isinstance(item["description"], str)
        assert item["description"]
    observe = rendered[0]
    args = observe["args"]
    assert isinstance(args, list)
    first = args[0]
    assert isinstance(first, dict)
    assert first == {
        "name": "record",
        "type": "record",
        "required": True,
        "description": "The index of the record in RECORDS (0-based).",
    }
    assert rendered[2]["preconditions"] == ["active:$entry", "situation:$entry"]


def test_builtin_effects_name_only_the_nine_primitives() -> None:
    for verb in BUILTIN_VERBS:
        for effect in verb.effects:
            assert effect.primitive in PRIMITIVES
