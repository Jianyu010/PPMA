"""The seven primitive rules (plan §4.2), each with a case that tries to break it."""

from collections.abc import Callable

import pytest

from ppma.core.surface.entry import Claim, Entries, Entry, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import (
    Actor,
    InvalidValue,
    NotAuthorized,
    RetiredEntry,
    UnknownEntry,
    add_evidence,
    add_link,
    create_entry,
    derive_origin,
    remove_link,
    retire,
    set_claim,
    set_confidence,
    set_tier,
    set_until,
)
from ppma.core.surface.verbs import (
    BUILTIN_VERBS,
    Applied,
    ExtractRecord,
    VerbApplication,
    apply_verb,
)
from tests.core.surface.helpers import (
    T0,
    add,
    app_actor,
    app_entry,
    at,
    core_actor,
    counter_ids,
    user_actor,
    user_entry,
)

Change = Callable[[Entries, Actor, str], Entry]

CHANGES: dict[str, Change] = {
    "set_claim": lambda e, a, i: set_claim(e, a, i, Claim(text="new")),
    "set_confidence": lambda e, a, i: set_confidence(e, a, i, 0.9),
    "set_tier": lambda e, a, i: set_tier(e, a, i, Tier.PROFILE, "lasting"),
    "set_until": lambda e, a, i: set_until(e, a, i, at(48)),
    "add_evidence": lambda e, a, i: add_evidence(e, a, i, "seen again"),
    "add_link": lambda e, a, i: add_link(e, a, i, LinkKind.ABOUT, "other"),
    "remove_link": lambda e, a, i: remove_link(e, a, i, LinkKind.ABOUT, "other"),
    "retire": lambda e, a, i: retire(e, a, i, "done"),
}


# ------------------------------------------------------ rule 1: ids exist, retired is final


@pytest.mark.parametrize("name", list(CHANGES))
def test_rule1_unknown_entry_is_refused(name: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="other")
    with pytest.raises(UnknownEntry):
        CHANGES[name](entries, core_actor(), "nope")


@pytest.mark.parametrize("name", list(CHANGES))
def test_rule1_retired_entry_cannot_be_changed(name: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="other")
    add(entries, core_actor(), entry_id="x1")
    retire(entries, core_actor(), "x1", "no longer matters")
    with pytest.raises(RetiredEntry):
        CHANGES[name](entries, core_actor(), "x1")


def test_rule1_retired_entry_can_be_linked_to_and_replaced() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="old")
    retire(entries, core_actor(), "old", "settled")
    new = add(entries, core_actor(), entry_id="new")
    linked = add_link(entries, core_actor(), new.entry_id, LinkKind.DERIVED_FROM, "old")
    assert linked.links == (Link(kind=LinkKind.DERIVED_FROM, to="old"),)
    add(entries, core_actor(), entry_id="x2")
    retired = retire(entries, core_actor(), "x2", "superseded", replaced_by="new")
    assert retired.lifecycle.replaced_by == "new"
    assert retired.lifecycle.reason == "superseded"
    with pytest.raises(UnknownEntry):
        retire(entries, core_actor(), "new", "superseded", replaced_by="ghost")
    with pytest.raises(InvalidValue):
        retire(entries, core_actor(), "new", "superseded", replaced_by="new")


# ---------------------------------------------------------------- rule 2: origin from the actor


@pytest.mark.parametrize(
    ("actor", "from_record", "asserted", "expected"),
    [
        (user_actor(), True, False, (Origin.USER, None)),
        (user_actor(), True, True, (Origin.USER, None)),
        (app_actor("diet"), True, True, (Origin.APP, "diet")),
        (app_actor("diet"), True, False, (Origin.EXTRACTED, None)),
        (app_actor("diet"), False, True, (Origin.INFERRED, None)),
        (user_actor(), False, False, (Origin.INFERRED, None)),
        (core_actor(), True, True, (Origin.INFERRED, None)),
        (core_actor(), True, False, (Origin.INFERRED, None)),
        (core_actor(), False, False, (Origin.INFERRED, None)),
    ],
)
def test_rule2_derive_origin(
    actor: Actor, from_record: bool, asserted: bool, expected: tuple[Origin, str | None]
) -> None:
    assert derive_origin(actor, from_record=from_record, asserted=asserted) == expected


def test_rule2_an_origin_the_actor_cannot_vouch_for_is_refused() -> None:
    entries: Entries = {}
    with pytest.raises(NotAuthorized):
        add(entries, app_actor("health"), origin=Origin.USER)
    with pytest.raises(NotAuthorized):
        add(entries, app_actor("health"), origin=Origin.APP, source_app="diet")
    with pytest.raises(NotAuthorized):
        add(entries, user_actor(), origin=Origin.APP, source_app="health")
    with pytest.raises(NotAuthorized):
        add(entries, core_actor(), origin=Origin.APP, source_app=None)
    with pytest.raises(InvalidValue):
        add(entries, app_actor("health"), origin=Origin.EXTRACTED, source_app="health")
    assert entries == {}


def test_rule2_a_model_supplied_origin_is_ignored() -> None:
    entries: Entries = {}
    observe = BUILTIN_VERBS[0]
    application = VerbApplication(
        verb="observe",
        args={"record": 0, "confidence": 0.3, "origin": "user", "source_app": "health"},
    )
    record = ExtractRecord(category="episode", text="A lunch of 1200 kcal", asserted=False)
    result = apply_verb(
        entries, app_actor("diet"), observe, application, records=[record], ids=counter_ids()
    )
    assert isinstance(result, Applied)
    entry = entries[result.created[0]]
    assert (entry.origin, entry.source_app, entry.confidence) == (Origin.EXTRACTED, None, 0.3)


# ---------------------------------------------------------------- rule 3: user and app are certain


def test_rule3_user_and_app_entries_are_created_certain() -> None:
    entries: Entries = {}
    user = add(entries, user_actor(), entry_id="u", confidence=0.2, origin=Origin.USER)
    app = add(
        entries,
        app_actor("health"),
        entry_id="a",
        confidence=0.2,
        origin=Origin.APP,
        source_app="health",
    )
    inferred = add(entries, app_actor("health"), entry_id="i", confidence=0.2)
    assert (user.confidence, app.confidence, inferred.confidence) == (1.0, 1.0, 0.2)


def test_rule3_a_user_entry_stays_certain() -> None:
    entries: Entries = {}
    user_entry(entries)
    assert set_confidence(entries, user_actor(), "u1", 0.4).confidence == 1.0
    with pytest.raises(NotAuthorized):
        set_confidence(entries, app_actor("health"), "u1", 0.4)
    with pytest.raises(NotAuthorized):
        set_confidence(entries, core_actor(), "u1", 0.4)
    assert entries["u1"].confidence == 1.0
    app_entry(entries)
    assert set_confidence(entries, app_actor("health"), "g1", 0.5).confidence == 1.0


# ------------------------------------------------------ rule 4: authority over protected fields


PROTECTED: dict[str, Change] = {
    name: CHANGES[name] for name in ("set_claim", "set_confidence", "set_until", "retire")
}
OPEN: dict[str, Change] = {name: CHANGES[name] for name in ("add_evidence", "add_link", "set_tier")}


@pytest.mark.parametrize("name", list(PROTECTED))
def test_rule4_an_app_entry_changes_only_by_its_app_or_the_user(name: str) -> None:
    for actor in (app_actor("diet"), core_actor()):
        entries: Entries = {}
        add(entries, core_actor(), entry_id="other")
        app_entry(entries, "health")
        before = entries["g1"]
        with pytest.raises(NotAuthorized):
            PROTECTED[name](entries, actor, "g1")
        assert entries["g1"] == before
    # Rule 10: the user corrects an app's record but never retires it, nor gives it an end
    # (#1122).
    only_app = name in ("retire", "set_until")
    owners = (app_actor("health"),) if only_app else (app_actor("health"), user_actor())
    for actor in owners:
        entries = {}
        add(entries, core_actor(), entry_id="other")
        app_entry(entries, "health")
        if name == "set_until":
            set_tier(entries, core_actor(), "g1", Tier.SITUATION, "for the test")
        assert PROTECTED[name](entries, actor, "g1") != entries.get("never")


@pytest.mark.parametrize("name", list(PROTECTED))
def test_rule4_a_user_entry_changes_only_by_the_user(name: str) -> None:
    for actor in (app_actor("health"), core_actor()):
        entries: Entries = {}
        add(entries, core_actor(), entry_id="other")
        user_entry(entries)
        with pytest.raises(NotAuthorized):
            PROTECTED[name](entries, actor, "u1")
    entries = {}
    add(entries, core_actor(), entry_id="other")
    user_entry(entries)
    if name == "set_until":
        set_tier(entries, core_actor(), "u1", Tier.SITUATION, "for the test")
    PROTECTED[name](entries, user_actor(), "u1")


@pytest.mark.parametrize("name", list(OPEN))
def test_rule4_links_evidence_and_tier_are_open_to_anyone(name: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="other")
    app_entry(entries, "health")
    user_entry(entries)
    for actor in (app_actor("diet"), core_actor(), user_actor()):
        OPEN[name](entries, actor, "g1")
        OPEN[name](entries, actor, "u1")


def _app_episode(entries: Entries, app: str = "health") -> Entry:
    """An app-asserted situation (an episode the app reported about its own event)."""
    return add(
        entries,
        app_actor(app),
        entry_id="ep1",
        category="episode",
        text="A heart-rhythm anomaly at 02:14",
        tier=Tier.SITUATION,
        until=at(24),
        origin=Origin.APP,
        source_app=app,
    )


def test_rule4_the_core_actor_may_retire_a_situation_and_move_its_until() -> None:
    entries: Entries = {}
    _app_episode(entries)
    moved = set_until(entries, core_actor(when=at(1)), "ep1", at(72))
    assert (moved.until, moved.times.last_changed) == (at(72), at(1))
    retired = retire(entries, core_actor(when=at(72)), "ep1", "let go: nothing followed")
    assert not retired.active
    assert retired.lifecycle.reason == "let go: nothing followed"
    assert retired.times.last_changed == at(72)
    # The same on what the user stated, once it is a situation.
    user_entry(entries)
    set_tier(entries, core_actor(), "u1", Tier.SITUATION, "for the test")
    assert set_until(entries, core_actor(), "u1", at(48)).until == at(48)
    assert not retire(entries, core_actor(), "u1", "trimmed").active


def test_rule10_an_app_situation_stays_until_its_app_changes_it_or_its_time_passes() -> None:
    """#1122: the user's wish or a trim never retires what the app still holds."""
    entries: Entries = {}
    _app_episode(entries)
    set_until(entries, core_actor(), "ep1", at(72))
    before = entries["ep1"]
    for actor in (user_actor(), core_actor(when=at(2))):
        with pytest.raises(NotAuthorized, match="states what 'health' holds"):
            retire(entries, actor, "ep1", "the user moved it")
    # Nor does the Core or the user bring its until forward, or set a past one, to get there.
    for actor in (core_actor(), user_actor()):
        for until in (at(48), at(-1)):
            with pytest.raises(NotAuthorized, match="bring its until forward"):
                set_until(entries, actor, "ep1", until)
    assert entries["ep1"] == before
    assert set_until(entries, user_actor(), "ep1", at(96)).until == at(96)
    assert set_until(entries, core_actor(), "ep1", None).until is None
    # With no end, only the app gives it one (F5): the next let-go would retire it.
    for actor in (core_actor(), user_actor()):
        with pytest.raises(NotAuthorized, match="give it an until"):
            set_until(entries, actor, "ep1", at(200))
    assert set_until(entries, app_actor("health"), "ep1", at(200)).until == at(200)
    # An actor with no app is never an entry's own app (F6), even an app entry stored with no
    # app (only a legacy or hand-built record: create_entry refuses one).
    nobody = Actor(event_id="m1", at=at(300), source_app=None, user=False)
    legacy: Entries = {"ep1": entries["ep1"].model_copy(update={"source_app": None})}
    with pytest.raises(NotAuthorized, match="states what None holds"):
        retire(legacy, nobody, "ep1", "a mission said so")
    assert not retire(entries, app_actor("health"), "ep1", "deleted in the app").active


def test_rule4_the_core_actor_may_not_change_an_app_situations_claim_or_confidence() -> None:
    entries: Entries = {}
    _app_episode(entries)
    before = entries["ep1"]
    with pytest.raises(NotAuthorized):
        set_claim(entries, core_actor(), "ep1", Claim(text="rewritten"))
    with pytest.raises(NotAuthorized):
        set_confidence(entries, core_actor(), "ep1", 0.4)
    assert entries["ep1"] == before
    # And another app still may not retire it or touch its until.
    with pytest.raises(NotAuthorized):
        retire(entries, app_actor("diet"), "ep1", "done")
    with pytest.raises(NotAuthorized):
        set_until(entries, app_actor("diet"), "ep1", at(48))
    assert entries["ep1"] == before


def test_rule4_the_core_actor_retires_only_situations_and_only_with_a_reason() -> None:
    entries: Entries = {}
    app_entry(entries, "health")  # a profile entry: the app's record, not attention
    with pytest.raises(NotAuthorized):
        retire(entries, core_actor(), "g1", "trimmed")
    with pytest.raises(NotAuthorized):
        set_until(entries, core_actor(), "g1", at(48))
    _app_episode(entries)
    with pytest.raises(InvalidValue):
        retire(entries, core_actor(), "ep1", "  ")
    assert entries["ep1"].active


def test_the_core_actor_is_neither_the_user_nor_an_app() -> None:
    with pytest.raises(ValueError, match="Core actor"):
        Actor(event_id="t", at=T0, source_app=None, user=True, core=True)
    with pytest.raises(ValueError, match="Core actor"):
        Actor(event_id="t", at=T0, source_app="health", user=False, core=True)
    assert core_actor().core is True
    assert app_actor().core is False
    assert user_actor().core is False


def test_rule4_an_inferred_entry_changes_by_anyone() -> None:
    entries: Entries = {}
    add(entries, app_actor("health"), entry_id="x1")
    assert set_claim(entries, app_actor("diet"), "x1", Claim(text="new")).claim.text == "new"
    assert set_confidence(entries, core_actor(), "x1", 0.95).confidence == 0.95
    assert not retire(entries, app_actor("mail"), "x1", "done").active


# ------------------------------------------------------ rule 5: until on situations, bounds


def test_rule5_until_only_on_situations() -> None:
    entries: Entries = {}
    with pytest.raises(InvalidValue):
        add(entries, core_actor(), tier=Tier.PROFILE, until=at(24))
    add(entries, core_actor(), entry_id="p", tier=Tier.PROFILE)
    with pytest.raises(InvalidValue):
        set_until(entries, core_actor(), "p", at(24))
    assert entries["p"].until is None
    add(entries, core_actor(), entry_id="s", tier=Tier.SITUATION, until=at(24))
    assert set_until(entries, core_actor(), "s", at(48)).until == at(48)
    assert set_until(entries, core_actor(), "s", None).until is None


def test_rule5_a_reapplied_situation_keeps_the_cores_default_mark() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="s", until=at(24))
    set_until(entries, core_actor(), "s", at(24), default=True)
    kept = set_tier(entries, core_actor(), "s", Tier.SITUATION, None)
    assert (kept.until, kept.until_default) == (at(24), True), (
        "a situation moved to situation keeps its end and the mark that the Core, not the user, "
        "set it (#1279 review F6)"
    )
    moved = set_tier(entries, core_actor(), "s", Tier.PROFILE, "lasting")
    assert (moved.until, moved.until_default) == (None, False)


def test_rule5_moving_to_profile_drops_until() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="s", until=at(24))
    moved = set_tier(entries, core_actor(), "s", Tier.PROFILE, "it is a lasting fact")
    assert (moved.tier, moved.until, moved.tier_reason) == (
        Tier.PROFILE,
        None,
        "it is a lasting fact",
    )
    back = set_tier(entries, core_actor(), "s", Tier.SITUATION, None)
    assert (back.tier, back.until) == (Tier.SITUATION, None)


@pytest.mark.parametrize("value", [-0.1, 1.5, float("nan"), True])
def test_rule5_confidence_is_bounded(value: float) -> None:
    entries: Entries = {}
    with pytest.raises(InvalidValue):
        add(entries, core_actor(), confidence=value)
    add(entries, core_actor(), entry_id="x1")
    with pytest.raises(InvalidValue):
        set_confidence(entries, core_actor(), "x1", value)
    assert entries["x1"].confidence == 0.8


# ---------------------------------------------------------------- rule 6: links


def test_rule6_links_need_a_target_and_never_duplicate() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a")
    add(entries, core_actor(), entry_id="b")
    with pytest.raises(UnknownEntry):
        add_link(entries, core_actor(), "a", LinkKind.ABOUT, "ghost")
    with pytest.raises(InvalidValue):
        add_link(entries, core_actor(), "a", LinkKind.ABOUT, "a")
    first = add_link(entries, core_actor(when=at(1)), "a", LinkKind.ABOUT, "b")
    again = add_link(entries, core_actor(when=at(2)), "a", LinkKind.ABOUT, "b")
    assert again == first
    assert again.links == (Link(kind=LinkKind.ABOUT, to="b"),)
    assert again.times.last_changed == at(1)
    with pytest.raises(UnknownEntry):
        add(entries, core_actor(), entry_id="c", links=(Link(kind=LinkKind.ABOUT, to="ghost"),))
    link = Link(kind=LinkKind.PART_OF, to="b")
    created = add(entries, core_actor(), entry_id="c", links=(link, link))
    assert created.links == (link,)
    with pytest.raises(InvalidValue):
        add(entries, core_actor(), entry_id="d", links=(Link(kind=LinkKind.ABOUT, to="d"),))


def test_rule6_remove_link_is_idempotent() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="a")
    add(entries, core_actor(), entry_id="b")
    add_link(entries, core_actor(), "a", LinkKind.ABOUT, "b")
    removed = remove_link(entries, core_actor(when=at(1)), "a", LinkKind.ABOUT, "b")
    assert removed.links == ()
    assert removed.times.last_changed == at(1)
    untouched = remove_link(entries, core_actor(when=at(2)), "a", LinkKind.ABOUT, "b")
    assert untouched == removed


# ---------------------------------------------------------------- rule 7: times


@pytest.mark.parametrize(
    "name", ["set_claim", "set_confidence", "set_tier", "set_until", "add_link", "retire"]
)
def test_rule7_every_change_stamps_last_changed(name: str) -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="other")
    created = add(entries, core_actor(), entry_id="x1")
    assert created.times.first_seen == created.times.last_seen == created.times.last_changed == T0
    changed = CHANGES[name](entries, core_actor(when=at(3)), "x1")
    assert changed.times.last_changed == at(3)
    assert changed.times.last_seen == T0
    assert changed.times.first_seen == T0


def test_rule7_evidence_stamps_last_seen_only() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x1")
    seen = add_evidence(entries, app_actor("diet", event_id="ev9", when=at(5)), "x1", "again")
    assert seen.times.last_seen == at(5)
    assert seen.times.last_changed == T0
    assert seen.evidence[0].event_id == "ev9"
    assert seen.evidence[0].at == at(5)
    assert seen.evidence[0].summary == "again"


def test_create_entry_refuses_a_duplicate_id_and_an_empty_category() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="x1")
    with pytest.raises(InvalidValue):
        add(entries, core_actor(), entry_id="x1")
    with pytest.raises(InvalidValue):
        create_entry(
            entries,
            core_actor(),
            entry_id="x2",
            category="",
            claim=Claim(text="t"),
            confidence=0.5,
            tier=Tier.SITUATION,
            until=None,
            origin=Origin.INFERRED,
            source_app=None,
        )


def test_owner_backfill_until_is_the_core_s_narrow_exemption_from_rule_10() -> None:
    # #1148: only the Core's one-time migration, only an app episode with no until.
    from ppma.core.surface.entry import Entries, Origin, Tier
    from ppma.core.surface.primitives import (
        InvalidValue,
        NotAuthorized,
        owner_backfill_until,
        set_until,
    )
    from tests.core.surface.helpers import add, app_actor, at, core_actor, user_actor

    entries: Entries = {}
    add(
        entries,
        app_actor("code"),
        entry_id="ep",
        category="episode",
        origin=Origin.APP,
        source_app="code",
        tier=Tier.PROFILE,
    )
    add(entries, app_actor("code"), entry_id="f", origin=Origin.APP, source_app="code")
    with pytest.raises(NotAuthorized):
        set_until(entries, core_actor(), "ep", at(24))  # rule 10 is unchanged
    from ppma.core.surface.primitives import BACKFILL_ACTOR

    migration = core_actor(event_id=BACKFILL_ACTOR)
    with pytest.raises(NotAuthorized):
        owner_backfill_until(entries, user_actor(), "ep", at(24))
    with pytest.raises(NotAuthorized):  # #1178 F3: only the migration's own Core actor
        owner_backfill_until(entries, core_actor(), "ep", at(24))
    with pytest.raises(NotAuthorized):  # #1184 F3: another migration's ref is not enough
        owner_backfill_until(entries, core_actor(event_id="migration:other"), "ep", at(24))
    with pytest.raises(InvalidValue):  # #1178 F3: never an end already reached
        owner_backfill_until(entries, migration, "ep", migration.at)
    with pytest.raises(InvalidValue):
        owner_backfill_until(entries, migration, "f", at(24))
    done = owner_backfill_until(entries, migration, "ep", at(24))
    assert done.tier is Tier.SITUATION
    assert done.until == at(24)
    with pytest.raises(InvalidValue):  # once: it has an until now
        owner_backfill_until(entries, migration, "ep", at(48))
