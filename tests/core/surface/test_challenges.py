"""Which side of a contradiction prevails (ADR-0025 Amendment 1 as revised, #1143).

Rule 10 keeps an app's record until its app changes it. A record someone has contradicted is
not removed but marked ``challenged`` with the entry that prevails: of the user's explicit
correction and the apps' records, the claim stated last. A plain wish of the user's ("move it")
marks nothing (#1122), and an app restating its unchanged record does not take back what the
user corrected.
"""

from datetime import datetime

import pytest

from ppma.core.surface.challenges import challenges
from ppma.core.surface.entry import Claim, Entries, EventSource, Link, LinkKind, Origin
from ppma.core.surface.primitives import (
    Actor,
    NotAuthorized,
    add_evidence,
    add_link,
    give_way,
    retire,
    set_claim,
    set_until,
)
from ppma.core.surface.render import render_surface
from tests.core.surface.helpers import add, at, core_actor

TENNIS = "Tennis match with friends 16:30-17:30"
CORRECTION = EventSource(app="inbox", type="user.correction")
REQUEST = EventSource(app="inbox", type="user.request")


def _user(source: EventSource = CORRECTION, *, when: datetime | None = None) -> Actor:
    moment = at(1) if when is None else when
    return Actor(event_id="u1", at=moment, source_app=None, user=True, sources=(source,))


def _app(app: str = "eventkit", *, event_id: str = "ev1", when: datetime | None = None) -> Actor:
    return Actor(
        event_id=event_id,
        at=at(0) if when is None else when,
        source_app=app,
        user=False,
        sources=(EventSource(app=app, type=f"{app}.block_changed"),),
    )


def _record(entries: Entries, app: str = "eventkit", *, entry_id: str = "cal1") -> None:
    add(
        entries,
        _app(app),
        entry_id=entry_id,
        category="event",
        text=TENNIS,
        data={"event_id": "EK-42"},
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app=app,
    )


def _said(entries: Entries, text: str, source: EventSource = CORRECTION) -> None:
    add(
        entries,
        _user(source),
        entry_id="mine",
        category="event",
        text=text,
        confidence=1.0,
        until=at(30),
        origin=Origin.USER,
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )


# ------------------------------------------------------------- when a claim was stated


def test_a_claim_is_stated_when_it_is_made_or_changed_never_when_it_is_seen_again() -> None:
    entries: Entries = {}
    _record(entries)
    assert entries["cal1"].times.stated == at(0)
    add_evidence(entries, _app(when=at(2)), "cal1", "reported again")
    set_until(entries, _app(when=at(3)), "cal1", at(40))
    set_claim(entries, _app(when=at(4)), "cal1", entries["cal1"].claim)
    assert entries["cal1"].times.stated == at(0)
    set_claim(entries, _app(when=at(5)), "cal1", Claim(text="Tennis 17:30-18:30"))
    assert entries["cal1"].times.stated == at(5)


def test_a_record_stored_before_stated_existed_reads_its_first_seen() -> None:
    entries: Entries = {}
    _record(entries)
    legacy = entries["cal1"].times.model_copy(update={"stated": None})
    entries["cal1"] = entries["cal1"].model_copy(update={"times": legacy})
    assert entries["cal1"].times.stated_at == at(0)


# ------------------------------------------------------------- who prevails


def test_the_users_correction_prevails_over_the_apps_record_and_marks_it() -> None:
    entries: Entries = {}
    _record(entries)
    _said(entries, "Tennis is at 17:30")
    marks = challenges(entries.values())
    assert set(marks) == {"cal1"}
    assert marks["cal1"].by == "mine"
    assert marks["cal1"].origin is Origin.USER
    # The record stays: it still holds the app's ids for a command to that app.
    assert entries["cal1"].active


def test_a_wish_to_change_what_an_app_holds_marks_nothing() -> None:
    """#1122: "move it to 17:30" is a request, not a fact: neither side prevails yet."""
    entries: Entries = {}
    _record(entries)
    _said(entries, "Move tennis to 17:30", REQUEST)
    assert challenges(entries.values()) == {}


def test_the_app_restating_its_unchanged_record_does_not_take_back_the_correction() -> None:
    entries: Entries = {}
    _record(entries)
    _said(entries, "Tennis is at 17:30")
    add_evidence(entries, _app(event_id="ev2", when=at(5)), "cal1", "reported again")
    assert challenges(entries.values())["cal1"].by == "mine"


def test_a_changed_report_from_its_app_prevails_over_an_older_correction() -> None:
    entries: Entries = {}
    _record(entries)
    _said(entries, "Tennis is at 17:30")
    set_claim(entries, _app(event_id="ev2", when=at(5)), "cal1", Claim(text="Tennis 18:00"))
    marks = challenges(entries.values())
    assert set(marks) == {"mine"}
    assert marks["mine"].by == "cal1"


def test_between_two_apps_the_newer_record_prevails_and_the_older_stays() -> None:
    entries: Entries = {}
    _record(entries, "eventkit")
    add(
        entries,
        _app("gmail", event_id="ev2", when=at(2)),
        entry_id="mail1",
        category="event",
        text="Tennis moved to 18:00",
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app="gmail",
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    marks = challenges(entries.values())
    assert (set(marks), marks["cal1"].by, marks["cal1"].source_app) == ({"cal1"}, "mail1", "gmail")
    # When the calendar itself reports later, it is the newer word.
    set_claim(entries, _app(event_id="ev3", when=at(4)), "cal1", Claim(text="Tennis 18:30"))
    assert challenges(entries.values())["mail1"].by == "cal1"


def test_two_apps_at_the_same_moment_leave_the_contradiction_open() -> None:
    entries: Entries = {}
    _record(entries, "eventkit")
    add(
        entries,
        _app("gmail", event_id="ev2"),
        entry_id="mail1",
        category="event",
        text="Tennis moved to 18:00",
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app="gmail",
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    assert challenges(entries.values()) == {}


def test_a_retired_challenger_or_an_inference_marks_nothing() -> None:
    entries: Entries = {}
    _record(entries)
    add(
        entries,
        core_actor(when=at(3)),
        entry_id="guess",
        text="Tennis was probably cancelled",
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    assert challenges(entries.values()) == {}
    _said(entries, "Tennis is at 17:30")
    retire(entries, _user(), "mine", "the user took it back")
    assert challenges(entries.values()) == {}


def test_the_surface_shows_which_side_prevails() -> None:
    entries: Entries = {}
    _record(entries)
    _said(entries, "Tennis is at 17:30")
    lines = render_surface(list(entries.values()), {})
    record = next(line for line in lines.splitlines() if '"id": "cal1"' in line)
    assert '"challenged": {"by": "mine"' in record
    assert "EK-42" in record  # the app's ids stay for the command that brings it in line
    mine = next(line for line in lines.splitlines() if '"id": "mine"' in line)
    assert "challenged" not in mine


# ------------------------------------------------------------- the correction gives way


def test_a_correction_gives_way_to_its_apps_changed_report() -> None:
    entries: Entries = {}
    _record(entries)
    _said(entries, "Tennis is at 17:30")
    changed = _app(event_id="ev2", when=at(5))
    set_claim(entries, changed, "cal1", Claim(text="Tennis 18:00"))
    gone = give_way(entries, changed, "mine", "cal1")
    assert not gone.active
    assert gone.lifecycle.replaced_by == "cal1"
    assert entries["cal1"].active


def test_only_its_app_with_a_newer_claim_makes_a_correction_give_way() -> None:
    entries: Entries = {}
    _record(entries)
    _record(entries, "gmail", entry_id="mail1")
    _said(entries, "Tennis is at 17:30")
    # The record is older than the correction: an unchanged re-report changes nothing.
    with pytest.raises(NotAuthorized, match="not stated after"):
        give_way(entries, _app(event_id="ev2", when=at(5)), "mine", "cal1")
    set_claim(entries, _app(event_id="ev2", when=at(5)), "cal1", Claim(text="Tennis 18:00"))
    for actor in (_app("gmail", when=at(6)), _user(when=at(6)), core_actor(when=at(6))):
        with pytest.raises(NotAuthorized):
            give_way(entries, actor, "mine", "cal1")
    # Nor to an app record the correction never contradicted.
    set_claim(entries, _app("gmail", event_id="ev3", when=at(6)), "mail1", Claim(text="18:30"))
    with pytest.raises(NotAuthorized, match="does not contradict"):
        give_way(entries, _app("gmail", when=at(6)), "mine", "mail1")
    assert entries["mine"].active


def test_a_correction_gives_way_when_the_apps_record_holds_the_link() -> None:
    """#1162 F5: ``challenges`` joins a pair whichever side holds ``contradicts``, so rule 11
    does too: a link on the app's record (or the record it replaced) to the user's correction."""
    entries: Entries = {}
    _record(entries)
    add(
        entries,
        _user(),
        entry_id="mine",
        category="event",
        text="Tennis is at 17:30",
        confidence=1.0,
        until=at(30),
        origin=Origin.USER,
    )
    add_link(entries, _app(event_id="ev2", when=at(2)), "cal1", LinkKind.CONTRADICTS, "mine")
    assert challenges(entries.values())["cal1"].by == "mine"
    # The app reports a new record replacing the old one, which keeps the link.
    changed = _app(event_id="ev3", when=at(5))
    add(
        entries,
        changed,
        entry_id="cal2",
        category="event",
        text="Tennis 18:00",
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app="eventkit",
    )
    retire(entries, changed, "cal1", "replaced", replaced_by="cal2")
    gone = give_way(entries, changed, "mine", "cal2")
    assert gone.lifecycle.replaced_by == "cal2"


# ------------------------------------------------------------- rule 10's scope (row 6)


@pytest.mark.parametrize("origin", [Origin.EXTRACTED, Origin.INFERRED, Origin.USER])
def test_the_core_lets_go_of_any_situation_but_an_apps_before_its_until(origin: Origin) -> None:
    """Rule 10 protects only ``origin: app``: what PPMA extracted or inferred and what the user
    said stay retirable by a let-go or a trim before their ``until``, and the Core may move their
    ``until`` forward (a mission's or a plan step's situation is one of these)."""
    entries: Entries = {}
    actor = (
        _user(REQUEST, when=at(0))
        if origin is Origin.USER
        else Actor(event_id="m1", at=at(0), source_app=None, user=False)
    )
    add(entries, actor, entry_id="s1", text="Waiting on the mission", until=at(30), origin=origin)
    early = core_actor(when=at(2))
    assert set_until(entries, early, "s1", at(3)).until == at(3)
    assert not retire(entries, early, "s1", "trimmed: stale").active
    _record(entries)
    with pytest.raises(NotAuthorized, match="states what 'eventkit' holds"):
        retire(entries, early, "cal1", "trimmed: stale")


def test_the_core_lets_go_of_an_apps_record_once_its_until_has_passed() -> None:
    entries: Entries = {}
    _record(entries)
    assert not retire(entries, core_actor(when=at(31)), "cal1", "its time has passed").active
