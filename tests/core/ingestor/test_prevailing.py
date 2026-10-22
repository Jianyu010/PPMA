"""Rule 19 (#1143): an app's changed report takes back what the user said against it."""

from collections.abc import Mapping

import pytest

from ppma.core.ingestor.prevailing import yield_to_app
from ppma.core.surface.entry import (
    Claim,
    Entries,
    Entry,
    EventSource,
    Link,
    LinkKind,
    Origin,
    Tier,
)
from ppma.core.surface.primitives import (
    APP_CHANGED,
    Actor,
    NotAuthorized,
    add_evidence,
    add_link,
    give_way,
    retire,
    set_claim,
)
from tests.core.surface.helpers import add, at


def _actor(app: str | None, *, when: int, event_id: str) -> Actor:
    if app is None:
        source = EventSource(app="inbox", type="user.correction")
        return Actor(event_id=event_id, at=at(when), source_app=None, user=True, sources=(source,))
    return Actor(event_id=event_id, at=at(when), source_app=app, user=False)


def _changed(entries: Entries, before: Mapping[str, Entry]) -> tuple[str, ...]:
    """What the run changed, as ``Surfaces.changed_ids`` gives it."""
    return tuple(i for i in sorted(entries) if before.get(i) != entries[i])


def _held() -> Entries:
    """EventKit's tennis match, and the user's correction of it an hour later."""
    entries: Entries = {}
    add(
        entries,
        _actor("eventkit", when=0, event_id="ev1"),
        entry_id="cal1",
        text="Tennis 16:30",
        data={"event_id": "EK-42"},
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app="eventkit",
    )
    add(
        entries,
        _actor(None, when=1, event_id="u1"),
        entry_id="mine",
        text="Tennis is at 17:30",
        confidence=1.0,
        until=at(30),
        origin=Origin.USER,
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    return entries


def test_the_apps_changed_record_retires_the_correction() -> None:
    entries = _held()
    before = dict(entries)
    report = _actor("eventkit", when=5, event_id="ev2")
    set_claim(entries, report, "cal1", Claim(text="Tennis 17:30", data={"event_id": "EK-42"}))
    lines = yield_to_app(entries, before, report, _changed(entries, before))
    assert lines == ["rule 19: mine gave way to cal1: eventkit reported a change since"]
    assert entries["mine"].lifecycle.reason == APP_CHANGED
    assert entries["mine"].lifecycle.replaced_by == "cal1"


def test_an_unchanged_re_report_keeps_the_correction() -> None:
    entries = _held()
    before = dict(entries)
    report = _actor("eventkit", when=5, event_id="ev2")
    add_evidence(entries, report, "cal1", "reported again")
    set_claim(entries, report, "cal1", entries["cal1"].claim)
    assert yield_to_app(entries, before, report, _changed(entries, before)) == []
    assert entries["mine"].active


def test_another_app_or_the_user_takes_nothing_back() -> None:
    entries = _held()
    before = dict(entries)
    for actor in (
        _actor("gmail", when=5, event_id="ev2"),
        _actor(None, when=5, event_id="u2"),
    ):
        assert yield_to_app(entries, before, actor, _changed(entries, before)) == []
    assert entries["mine"].active


def test_a_new_record_that_replaced_the_old_one_retires_the_correction_too() -> None:
    entries = _held()
    before = dict(entries)
    report = _actor("eventkit", when=5, event_id="ev2")
    add(
        entries,
        report,
        entry_id="cal2",
        text="Tennis 17:30",
        confidence=1.0,
        until=at(30),
        origin=Origin.APP,
        source_app="eventkit",
    )

    retire(entries, report, "cal1", "moved", replaced_by="cal2")
    assert yield_to_app(entries, before, report, _changed(entries, before)) == [
        "rule 19: mine gave way to cal2: eventkit reported a change since"
    ]


def test_only_what_this_run_changed_is_read_for_a_changed_report() -> None:
    """#1162 F6: rule 19 reads the run's changed ids, not every entry, for its records."""
    entries = _held()
    before = dict(entries)
    report = _actor("eventkit", when=5, event_id="ev2")
    set_claim(entries, report, "cal1", Claim(text="Tennis 17:30", data={"event_id": "EK-42"}))
    assert yield_to_app(entries, before, report, ()) == []
    assert entries["mine"].active


def test_a_correction_that_already_gave_way_takes_no_other_user_entry_with_it() -> None:
    """#1168 review F1: only the app's records are a record's lineage. A correction retired
    into the record by rule 19 is not, so what it contradicted (the user's standing preference)
    never gives way to the app's later reports."""
    entries = _held()
    add(
        entries,
        _actor(None, when=0, event_id="u0"),
        entry_id="pref",
        text="I play tennis on weekday evenings",
        confidence=1.0,
        tier=Tier.PROFILE,
        origin=Origin.USER,
    )
    add_link(entries, _actor(None, when=1, event_id="u1"), "mine", LinkKind.CONTRADICTS, "pref")
    before = dict(entries)
    first = _actor("eventkit", when=2, event_id="ev2")
    set_claim(entries, first, "cal1", Claim(text="Tennis 17:30", data={"event_id": "EK-42"}))
    assert yield_to_app(entries, before, first, _changed(entries, before)) == [
        "rule 19: mine gave way to cal1: eventkit reported a change since"
    ]
    before = dict(entries)
    again = _actor("eventkit", when=5, event_id="ev3")
    set_claim(entries, again, "cal1", Claim(text="Tennis 18:00", data={"event_id": "EK-42"}))
    assert yield_to_app(entries, before, again, _changed(entries, before)) == []
    with pytest.raises(NotAuthorized, match="does not contradict"):
        give_way(entries, again, "pref", "cal1")
    assert entries["pref"].active
