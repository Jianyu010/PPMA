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
    claimed = holding.claimed(report(None), "c1", now=T0)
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
    claimed = holding.claimed(report(None), "c1", now=T0)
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
    first = holding.claimed(report(None), "c1", now=T0)
    second = holding.claimed(first, "c2", now=T0)
    settled = holding.claim_answered(second, "c1", result="won", event_id="o1", now=T0)
    assert settled.holder == "ppma", "the first claim's outcome wins"
    assert settled.claim == "c1"
    assert settled.claim_state == "won"
    told = report(settled, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(minutes=1))
    assert told.holder == "ppma", "the app's report of the claim it settled is PPMA's"
    assert told.claim_state == "won", "and it keeps the won claim"


def test_an_unconfirmed_claim_is_not_a_lost_one() -> None:
    """#2109: the app never said what became of it, so it is neither won nor somebody else's."""
    claimed = holding.claimed(report(None), "c1", now=T0)
    unconfirmed = holding.claim_answered(claimed, "c1", result="unsettled", event_id="o1", now=T0)
    assert unconfirmed.claim == "c1", "the attempt may still be the claim in force"
    assert unconfirmed.claim_state is None, "not lost: the app never said so"
    settled = report(unconfirmed, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(1))
    assert settled.holder == "ppma", "the app's later report settles it as PPMA's claim"
    assert settled.claim_state == "won"


def test_an_app_that_reported_someone_else_settles_an_unconfirmed_claim() -> None:
    claimed = holding.claimed(report(None), "c1", now=T0)
    unconfirmed = holding.claim_answered(claimed, "c1", result="unsettled", event_id="o1", now=T0)
    taken = report(unconfirmed, "other", who="Lin", event_id="e2", now=T0 + timedelta(minutes=5))
    assert taken.holder == "other"
    assert taken.claim is None, "the app shows nothing of PPMA's: the attempt is over"
    assert taken.claims == ("c1",), "but a report of that attempt arriving late is still PPMA's"
    late = report(taken, "user", causation_id="c1", event_id="e3", now=T0 + timedelta(minutes=6))
    assert late.holder == "ppma", "the attempt did land: it is PPMA's claim after all"


def test_a_won_claim_keeps_the_other_attempts_in_flight_attributable() -> None:
    """#2109 F1: outcomes arrive in either order, so a win does not discard the other attempts."""
    first = holding.claimed(report(None), "c1", now=T0)
    second = holding.claimed(first, "c2", now=T0)
    won = holding.claim_answered(second, "c2", result="won", event_id="o2", now=T0)
    told = report(won, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(minutes=1))
    assert told.holder == "ppma", "the app's report of the other attempt is still PPMA's"
    assert told.claim_state == "won"


def test_an_app_report_naming_a_claim_keeps_the_other_attempts() -> None:
    """#2109 F2: a report settles which claim is in force, not which attempts may still be."""
    first = holding.claimed(report(None), "c1", now=T0)
    second = holding.claimed(first, "c2", now=T0)
    settled = report(second, "user", causation_id="c1", event_id="e2", now=T0)
    assert settled.claim == "c1"
    assert "c2" in settled.claims
    later = report(settled, "user", causation_id="c2", event_id="e3", now=T0 + timedelta(minutes=1))
    assert later.holder == "ppma", "the other attempt's report is still PPMA's"


def test_an_unsettled_claim_joins_the_claims_in_flight() -> None:
    """#2109 F3, F6: a legacy hold keeps its attempt attributable, and the wait starts now."""
    later = T0 + timedelta(minutes=5)
    legacy = holding.claimed(report(None), "c1", now=T0).model_copy(
        update={"claims": (), "claimed_at": None}
    )
    unconfirmed = holding.claim_answered(legacy, "c1", result="unsettled", event_id="o1", now=later)
    assert unconfirmed.claims == ("c1",)
    assert unconfirmed.claimed_at == later, "the quiet period starts when the app failed to answer"
    retried = holding.claimed(unconfirmed, "c2", now=later)
    told = report(retried, "user", causation_id="c1", event_id="e2", now=T0 + timedelta(minutes=6))
    assert told.holder == "ppma", "the app's report of the first attempt is still PPMA's"


def test_an_ambiguous_outcome_does_not_take_back_a_confirmed_win() -> None:
    """#2109 F5: the app named the claim as its hold's cause; a late `failed` cannot undo it."""
    claimed = holding.claimed(report(None), "c1", now=T0)
    won = report(claimed, "user", causation_id="c1", event_id="e2", now=T0)
    assert won.claim_state == "won"
    late = holding.claim_answered(
        won, "c1", result="unsettled", event_id="o1", now=T0 + timedelta(minutes=1)
    )
    assert late.claim == "c1"
    assert late.claim_state == "won", "an outcome that says nothing does not demote a win"
    refreshed = report(late, "user", event_id="e3", now=T0 + timedelta(minutes=2))
    assert refreshed.holder == "ppma"
    assert refreshed.claim_state == "won"


def test_a_run_of_unsettled_attempts_never_drops_the_earliest() -> None:
    """#2109 F4: the app settles the race with the earliest claim (point 6), so it is kept."""
    hold = report(None)
    for i in range(6):
        hold = holding.claimed(hold, f"c{i}", now=T0)
        hold = holding.claim_answered(hold, f"c{i}", result="unsettled", event_id="o", now=T0)
    assert len(hold.claims) <= holding.MAX_CLAIMS
    assert "c0" in hold.claims, "the earliest attempt stays attributable"
    told = report(hold, "user", causation_id="c0", event_id="e2", now=T0 + timedelta(minutes=1))
    assert told.holder == "ppma"
    assert told.claim == "c0"


def test_a_release_records_every_attempt_still_in_flight() -> None:
    first = holding.claimed(report(None), "c1", now=T0)
    second = holding.claimed(first, "c2", now=T0)
    gone = holding.released(second, trigger="c9", now=T0)
    assert gone.claims == ()
    assert {"c1", "c2"} <= set(gone.released)
    assert report(gone, "user", causation_id="c1").holder == "user", "no longer PPMA's"


def test_a_new_owner_handover_reopens_a_lost_claim_without_granting_ownership() -> None:
    handed = holding.handed_over(report(None), "request", "r1", now=T0)
    lost = holding.claim_answered(
        holding.claimed(handed, "c1", now=T0), "c1", result="lost", event_id="o1", now=T0
    )
    assert lost.claim_state == "lost"
    assert holding.handed_over(lost, "request", "r1", now=T0) == lost
    renewed = holding.handed_over(lost, "request", "r2", now=T0 + timedelta(minutes=1))
    assert renewed.claim is None
    assert renewed.claim_state is None
    assert renewed.holder == "none"
    assert renewed.handover == "r2"
    assert renewed.handover_at == T0 + timedelta(minutes=1)
    # An old outcome cannot win the replacement claim.
    assert holding.claim_answered(renewed, "c1", result="won", event_id="late", now=T0) == renewed


def test_reopening_a_lost_claim_does_not_erase_a_competing_hard_holder() -> None:
    other = report(None, "other", who="Lin")
    lost = holding.claim_answered(
        holding.claimed(other, "c1", now=T0), "c1", result="lost", event_id="o1", now=T0
    )
    renewed = holding.handed_over(lost, "request", "r2", now=T0)
    assert renewed.holder == "other"
    assert renewed.who == "Lin"
    assert renewed.strength == "hard"


def test_a_lost_claim_keeps_the_reported_cause_without_inventing_a_competing_holder() -> None:
    lost = holding.claim_answered(
        holding.claimed(report(None), "c1", now=T0),
        "c1",
        result="lost",
        event_id="o1",
        now=T0,
        failure="GitHub refused the claim (PoolTimeout).",
    )
    assert lost.holder == "none"
    assert lost.claim_failure == "GitHub refused the claim (PoolTimeout)."
    item = report(None)
    assert item.claim_failure is None
    assert report(lost, "none", event_id="refresh").claim_failure == lost.claim_failure
    assert report(lost, "other", who="Lin", event_id="conflict").claim_failure is None
    assert holding.claimed(lost, "c2", now=T0).claim_failure is None


def test_an_unsettled_attempt_keeps_no_cause() -> None:
    """#2109: a failed handler proved nothing, so there is no refusal to report."""
    unsettled = holding.claim_answered(
        holding.claimed(report(None), "c1", now=T0),
        "c1",
        result="unsettled",
        event_id="o1",
        now=T0,
        failure="GitHub is unreachable (PoolTimeout).",
    )
    assert unsettled.claim_failure is None
    assert unsettled.claim_state is None


@pytest.mark.parametrize("state", ["pending", "won"])
def test_a_new_owner_request_does_not_replace_an_inflight_or_won_claim(state: str) -> None:
    handed = holding.handed_over(report(None), "request", "r1", now=T0)
    claimed = holding.claimed(handed, "c1", now=T0)
    if state == "won":
        claimed = holding.claim_answered(claimed, "c1", result="won", event_id="o1", now=T0)
    renewed = holding.handed_over(claimed, "request", "r2", now=T0)
    if state == "won":
        assert renewed == claimed
    else:
        assert renewed.claim == claimed.claim
        assert renewed.claim_state == "pending"
        assert renewed.handover == "r2"
        assert renewed.claim_handover == "r1"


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


@pytest.mark.parametrize("legacy", [False, True])
def test_a_handover_during_a_pending_claim_authorizes_one_retry_after_failure(legacy: bool) -> None:
    first = holding.handed_over(report(None), "request", "r1", now=T0)
    pending = holding.claimed(first, "c1", now=T0)
    if legacy:
        pending = pending.model_copy(update={"claim_handover": None})
    renewed = holding.handed_over(pending, "request", "r2", now=T0)
    assert renewed.claim == "c1"
    failed = holding.claim_answered(renewed, "c1", result="lost", event_id="o1", now=T0)
    assert failed.claim is None
    assert failed.claim_state is None
    assert failed.holder == "none"
    assert holding.claim_answered(failed, "c1", result="won", event_id="late", now=T0) == failed
    second = holding.claimed(failed, "c2", now=T0)
    lost = holding.claim_answered(second, "c2", result="lost", event_id="o2", now=T0)
    assert lost.claim_state == "lost"
    assert holding.handed_over(lost, "request", "r2", now=T0) == lost


def test_legacy_pending_claim_without_a_new_handover_does_not_retry_itself() -> None:
    pending = holding.claimed(
        holding.handed_over(report(None), "request", "r1", now=T0), "c1", now=T0
    )
    pending = pending.model_copy(update={"claim_handover": None})
    failed = holding.claim_answered(pending, "c1", result="lost", event_id="o1", now=T0)
    assert failed.claim_state == "lost"


def test_an_offer_during_a_pending_claim_authorizes_one_replacement_claim() -> None:
    # A claim issued with no hand-over behind it (``take_open``) remembers ``""`` (#2165 F7).
    pending = holding.claimed(report(None), "c1", now=T0)
    assert pending.claim_handover == ""
    offered = report(pending, "none", offered=True, event_id="e2")
    assert offered.claim == "c1"
    assert offered.handover_kind == "offered"
    refused = holding.claim_answered(offered, "c1", result="lost", event_id="o1", now=T0)
    assert refused.claim is None
    assert refused.claim_state is None
    again = holding.claimed(refused, "c2", now=T0)
    assert again.claim_handover == "e2"
    repeated = holding.claim_answered(again, "c2", result="lost", event_id="o2", now=T0)
    assert repeated.claim_state == "lost", "the same offer never authorizes a second retry"


def test_a_later_refusal_without_a_cause_keeps_the_one_the_app_reported() -> None:
    pending = holding.claimed(report(None), "c1", now=T0)
    first = holding.claim_answered(
        pending, "c1", result="lost", event_id="o1", now=T0, failure="GitHub refused it."
    )
    assert first.claim_failure == "GitHub refused it."
    again = holding.claim_answered(first, "c1", result="lost", event_id="o2", now=T0)
    assert again.claim_failure == "GitHub refused it.", "a silent outcome cannot erase the cause"


def test_a_new_offer_after_a_refused_claim_reopens_it_without_granting_ownership() -> None:
    # The app offering the work again is the invitation the contract promises a retry for
    # (#2165 F10); the claim itself still has to be won.
    lost = holding.claim_answered(
        holding.claimed(report(None), "c1", now=T0), "c1", result="lost", event_id="o1", now=T0
    )
    assert lost.claim_state == "lost"
    offered = report(lost, "none", offered=True, event_id="e2")
    assert offered.claim is None
    assert offered.claim_state is None
    assert offered.handover_kind == "offered"
    assert offered.holder == "none", "the offer reopens the claim, not the work"
    assert offered.claim_failure is None
    refreshed = report(offered, "none", offered=True, event_id="e3")
    assert refreshed.handover == "e2", "the same offer's refresh is not a new invitation"


def test_an_offer_during_a_legacy_pending_claim_still_authorizes_the_replacement() -> None:
    # A hold written before ``claim_handover`` existed deserializes it as ``None`` (#2165 F11).
    pending = holding.claimed(report(None), "c1", now=T0).model_copy(
        update={"claim_handover": None}
    )
    offered = report(pending, "none", offered=True, event_id="e2")
    assert offered.claim_handover == ""
    refused = holding.claim_answered(offered, "c1", result="lost", event_id="o1", now=T0)
    assert refused.claim is None
    assert refused.claim_state is None


def test_an_unsettled_claim_keeps_its_handover_and_takes_a_newer_one() -> None:
    # An attempt the app never settled is still possibly in force (#2165 F12): a plain refresh
    # must not wipe the hand-over it was issued with, and an owner instruction that arrives
    # while it is unresolved is one more invitation, exactly as during a pending claim.
    unsettled = holding.claim_answered(
        holding.claimed(report(None), "c1", now=T0), "c1", result="unsettled", event_id="o1", now=T0
    )
    assert unsettled.claim_state is None
    assert unsettled.claim_handover == ""
    refreshed = report(unsettled, "ppma", event_id="e2")
    assert refreshed.claim_handover == ""
    renewed = holding.handed_over(refreshed, "request", "r2", now=T0)
    assert renewed.claim == "c1"
    assert renewed.handover == "r2"
    refused = holding.claim_answered(renewed, "c1", result="lost", event_id="o2", now=T0)
    assert refused.claim is None
    assert refused.claim_state is None
