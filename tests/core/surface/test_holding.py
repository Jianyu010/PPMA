"""The holder record's transitions (ADR-0039 points 2, 3, 5, 6) and who may set it."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.core.surface import holding
from ppma.core.surface.categories import BUILTIN_CATEGORIES
from ppma.core.surface.entry import Claim, Entries, Hold, Origin, Tier
from ppma.core.surface.identity import identity_key
from ppma.core.surface.primitives import (
    Actor,
    InvalidValue,
    NotAuthorized,
    create_entry,
    set_holder,
)

T0 = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
WORK = "code://github/acme/app/issues/7"


def report(previous: Hold | None, holder: str = "none", **kwargs: Any) -> Hold:
    fields: dict[str, Any] = {
        "work": WORK,
        "holder": holder,
        "strength": "hard",
        "who": None,
        "offered": False,
        "until": None,
        "since": None,
        "causation_id": None,
        "event_id": "e1",
        "now": T0,
    }
    fields.update(kwargs)
    return holding.apply_report(previous, **fields)


def test_a_refresh_keeps_held_since_and_a_new_hold_resets_it() -> None:
    first = report(None, "user")
    refreshed = report(first, "user", event_id="e2", now=T0 + timedelta(hours=1))
    assert refreshed.held_since == T0
    assert refreshed.event_id == "e1"
    harder = report(first, "user", strength="soft", event_id="e3", now=T0 + timedelta(hours=2))
    assert harder.held_since == T0 + timedelta(hours=2)


def test_an_earlier_since_from_the_app_dates_a_new_hold() -> None:
    since = T0 - timedelta(days=1)
    assert report(None, "user", since=since).held_since == since
    assert report(None, "user", since=T0 + timedelta(days=1)).held_since == T0


def test_a_lapsed_soft_hold_and_an_unknown_value_read_as_unknown() -> None:
    soft = report(None, "user", strength="soft", until=T0 + timedelta(hours=1))
    assert soft.effective(T0) == "user"
    assert soft.effective(T0 + timedelta(hours=2)) == "unknown"
    assert report(None, "robot").effective(T0) == "unknown"


def test_causation_by_the_claim_reads_as_ppma_and_a_released_claim_does_not() -> None:
    claimed = holding.claimed(report(None), "c1")
    assert report(claimed, "user", causation_id="c1").holder == "ppma"
    gone = holding.released(claimed, trigger="c9", now=T0)
    assert "c1" in gone.released
    assert report(gone, "ppma", causation_id="c1").holder == "none"
    assert report(gone, "user", causation_id="c1").holder == "user"


def test_a_hand_over_by_request_survives_a_refresh_and_ends_on_a_newer_hard_hold() -> None:
    held = report(None, "user")
    handed = holding.handed_over(held, "request", "r1", now=T0 + timedelta(minutes=5))
    refreshed = report(handed, "user", event_id="e2", now=T0 + timedelta(hours=1))
    assert refreshed.handover == "r1", "the hold it was given over is only refreshed"
    taken = report(refreshed, "other", who="Lin", event_id="e3", now=T0 + timedelta(hours=2))
    assert taken.handover is None


def test_an_offered_hand_over_lasts_while_the_app_offers_it() -> None:
    offered = report(None, offered=True)
    assert offered.handover_kind == "offered"
    assert report(offered, offered=False, event_id="e2").handover is None


def test_a_lost_claim_clears_once_the_app_says_what_became_of_the_work() -> None:
    claimed = holding.claimed(report(None), "c1")
    lost = holding.claim_answered(claimed, "c1", result="lost", event_id="o1", now=T0)
    assert lost.claim_state == "lost"
    assert report(lost, "none", event_id="e2").claim_state == "lost", "same state: still lost"
    assert report(lost, "other", who="Lin", event_id="e3").claim is None


def test_a_later_attempt_does_not_erase_the_claim_the_app_settled() -> None:
    """#2109: the claim in force is the one the app settled, not the newest command PPMA issued.

    A second claim command issued while the first is pending must not make the app's report of
    the claim it actually made name a command the Core has dropped: that report reads as someone
    else's hold and clears PPMA's won claim (ADR-0039 points 3 and 6).
    """
    first = holding.claimed(report(None), "c1")
    second = holding.claimed(first, "c2")
    settled = holding.claim_answered(second, "c1", result="won", event_id="o1", now=T0)
    assert settled.holder == "ppma", "the first claim's outcome wins"
    assert settled.claim == "c1"
    assert settled.claim_state == "won"
    told = report(settled, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(minutes=1))
    assert told.holder == "ppma", "the app's report of the claim it settled is PPMA's"
    assert told.claim_state == "won", "and it keeps the won claim"


def test_an_unconfirmed_claim_is_not_a_lost_one() -> None:
    """#2109: the app never said what became of it, so it is neither won nor somebody else's."""
    claimed = holding.claimed(report(None), "c1")
    unconfirmed = holding.claim_answered(claimed, "c1", result="unsettled", event_id="o1", now=T0)
    assert unconfirmed.claim == "c1", "the attempt may still be the claim in force"
    assert unconfirmed.claim_state is None, "not lost: the app never said so"
    settled = report(unconfirmed, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(1))
    assert settled.holder == "ppma", "the app's later report settles it as PPMA's claim"
    assert settled.claim_state == "won"


def test_an_app_that_reported_someone_else_settles_an_unconfirmed_claim() -> None:
    claimed = holding.claimed(report(None), "c1")
    unconfirmed = holding.claim_answered(claimed, "c1", result="unsettled", event_id="o1", now=T0)
    taken = report(unconfirmed, "other", who="Lin", event_id="e2", now=T0 + timedelta(minutes=5))
    assert taken.holder == "other"
    assert taken.claim is None, "the app shows nothing of PPMA's: the attempt is over"
    assert not taken.claims


def test_a_release_records_every_attempt_still_in_flight() -> None:
    first = holding.claimed(report(None), "c1")
    second = holding.claimed(first, "c2")
    gone = holding.released(second, trigger="c9", now=T0)
    assert gone.claims == ()
    assert {"c1", "c2"} <= set(gone.released)
    assert report(gone, "user", causation_id="c1").holder == "user", "no longer PPMA's"


def test_only_the_core_or_the_entrys_own_app_sets_a_holder() -> None:
    entries: Entries = {}
    code = Actor(event_id="e1", at=T0, source_app="code", user=False)
    create_entry(
        entries,
        code,
        entry_id="c1",
        category="commitment",
        claim=Claim(text="Crash", data={"work": WORK}),
        confidence=1.0,
        tier=Tier.SITUATION,
        until=None,
        origin=Origin.APP,
        source_app="code",
    )
    hold = report(None, "user")
    for stranger in (
        Actor(event_id="e2", at=T0, source_app="mail", user=False),
        Actor(event_id="e3", at=T0, source_app=None, user=True),
    ):
        with pytest.raises(NotAuthorized):
            set_holder(entries, stranger, "c1", hold)
    assert set_holder(entries, code, "c1", hold).hold == hold
    core = Actor(event_id="t", at=T0, source_app=None, user=False, core=True)
    assert set_holder(entries, core, "c1", None).hold is None


def test_set_holder_is_no_verb_primitive() -> None:
    from ppma.core.surface.verbs import PRIMITIVES

    assert "set_holder" not in PRIMITIVES


def test_a_work_uri_identifies_a_commitment_alone() -> None:
    commitment = next(c for c in BUILTIN_CATEGORIES if c.name == "commitment")
    assert identity_key(commitment, {"work": WORK, "what": "a"}) == ("work", WORK)
    assert identity_key(commitment, {"owner": "user", "what": "Tennis"}) == ("user", "tennis")


def test_an_entry_without_a_hold_keeps_its_old_shape() -> None:
    entries: Entries = {}
    code = Actor(event_id="e1", at=T0, source_app="code", user=False)
    entry = create_entry(
        entries,
        code,
        entry_id="c1",
        category="commitment",
        claim=Claim(text="Crash"),
        confidence=1.0,
        tier=Tier.SITUATION,
        until=None,
        origin=Origin.APP,
        source_app="code",
    )
    assert "hold" not in entry.model_dump(mode="json")


def test_held_work_changes_only_by_its_own_app() -> None:
    """Rule 9 (#792): the user, another app, PPMA (no app) and the Core may not retire it."""
    from ppma.core.surface.primitives import retire

    entries: Entries = {}
    code = Actor(event_id="e1", at=T0, source_app="code", user=False)
    create_entry(
        entries,
        code,
        entry_id="c1",
        category="commitment",
        claim=Claim(text="Crash", data={"work": WORK}),
        confidence=1.0,
        tier=Tier.SITUATION,
        until=None,
        origin=Origin.APP,
        source_app="code",
    )
    set_holder(entries, code, "c1", report(None))
    for stranger in (
        Actor(event_id="e2", at=T0, source_app="mail", user=False),
        Actor(event_id="e3", at=T0, source_app=None, user=True),
        Actor(event_id="e4", at=T0, source_app=None, user=False),
        Actor(event_id="t", at=T0, source_app=None, user=False, core=True),
    ):
        with pytest.raises(NotAuthorized):
            retire(entries, stranger, "c1", "gone")
    assert not retire(entries, code, "c1", "closed").active


def test_held_work_with_no_app_is_not_changed_by_an_actor_with_no_app() -> None:
    """F4: rule 9 needs a named app; a PPMA actor (no app) does not match an entry with none."""
    from ppma.core.surface.primitives import retire

    entries: Entries = {}
    core = Actor(event_id="t", at=T0, source_app=None, user=False, core=True)
    create_entry(
        entries,
        core,
        entry_id="c1",
        category="commitment",
        claim=Claim(text="Crash", data={"work": WORK}),
        confidence=0.8,
        tier=Tier.SITUATION,
        until=None,
        origin=Origin.INFERRED,
        source_app=None,
    )
    set_holder(entries, core, "c1", report(None))
    with pytest.raises(NotAuthorized):
        retire(entries, Actor(event_id="e1", at=T0, source_app=None, user=False), "c1", "gone")


def test_no_new_entry_names_held_work() -> None:
    """F5: a contradict, or a supersede aimed elsewhere, cannot duplicate held work."""
    entries: Entries = {}
    code = Actor(event_id="e1", at=T0, source_app="code", user=False)
    common: dict[str, Any] = {
        "category": "commitment",
        "confidence": 1.0,
        "tier": Tier.SITUATION,
        "until": None,
    }
    claim = Claim(text="Crash", data={"work": WORK})
    create_entry(
        entries, code, entry_id="c1", claim=claim, origin=Origin.APP, source_app="code", **common
    )
    set_holder(entries, code, "c1", report(None))
    user = Actor(event_id="e2", at=T0, source_app=None, user=True)
    copy = Claim(text="Crash, mine", data={"work": f" {WORK.upper()} "})
    with pytest.raises(NotAuthorized):
        create_entry(
            entries, user, entry_id="c2", claim=copy, origin=Origin.USER, source_app=None, **common
        )
    from ppma.core.surface.primitives import set_claim

    create_entry(
        entries,
        user,
        entry_id="c4",
        claim=Claim(text="Lunch", data={}),
        origin=Origin.USER,
        source_app=None,
        **common,
    )
    with pytest.raises(NotAuthorized):
        set_claim(entries, user, "c4", copy)
    assert set_claim(entries, code, "c1", Claim(text="Crash!", data={"work": WORK})).active
    with pytest.raises(InvalidValue):
        set_claim(entries, code, "c1", Claim(text="Moved", data={"work": f"{WORK}0"}))
    other = Claim(text="Other", data={"work": f"{WORK}0"})
    create_entry(
        entries, user, entry_id="c3", claim=other, origin=Origin.USER, source_app=None, **common
    )


def test_the_note_tells_the_model_it_may_take_work_handed_over_to_it() -> None:
    from ppma.core.surface.render import hold_note

    assert "may take it although they hold it" in hold_note("user", "soft", handed_over=True)
    assert "may take it;" in hold_note("none", "hard", handed_over=True)
    assert "only when it holds it" in hold_note("user", "hard", handed_over=False)
    assert "only when it holds it" in hold_note("other", "hard", handed_over=True)
    assert "PPMA holds this work" in hold_note("ppma", "hard", handed_over=True)
