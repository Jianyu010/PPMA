"""ADR-0046: each app's handle joins the entry its report landed on, from typed facts only.

Covers points 2-4 and 7 below the system test (``tests/api/test_entry_handles.py``): how a
handle joined (``own``, ``model``, ``identity``, ``rule-20``), one handle on one entry (a move), a
removal report, an event that shaped several entries, the redirect to the entry holding an
app's handle, rule 20 finding another app's entry by identity, what a reader of the text an app
re-reported still holds after the edit, and the read-only sentence leaving the claim once another
app's handle may change the item.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.ingestor.applying import Pending, apply_all
from ppma.core.ingestor.changeability import apply_newest, mark_unchangeable
from ppma.core.ingestor.handles import attach_handles
from ppma.core.retrieval.lookup import render_digest
from ppma.core.retrieval.types import EntryView, entry_version
from ppma.core.surface.categories import BUILTIN_CATEGORIES, by_name
from ppma.core.surface.entry import (
    Claim,
    Entries,
    Entry,
    Evidence,
    Handle,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from ppma.core.surface.handles import can_change, handles_of
from ppma.core.surface.menu import preview
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import Applied, ExtractRecord, VerbApplication
from ppma.core.surface.verbs import BUILTIN_VERBS
from ppma_contracts.envelope import Kind, Message, Source
from tests.core.surface.helpers import counter_ids

NOW = datetime(2026, 10, 23, 11, 23, tzinfo=UTC)
VERBS = {verb.name: verb for verb in BUILTIN_VERBS}
CATEGORIES = by_name(BUILTIN_CATEGORIES)
READ_ONLY = "PPMA can read it but not change it"
EVENTS = {"gcal": "01M5M83RV3GS1K968T2GWVKSKA", "eventkit": "01M5M83RV3GS1K968T2GWVKSKB"}
"""Each app's report, as a ledger id."""


def _event(
    app: str, item_id: str, *, writable: bool | None = None, type_: str = "", event_id: str = ""
) -> Message:
    payload: dict[str, Any] = {"id": item_id, "calendar": "Home"}
    if writable is not None:
        payload["writable"] = writable
    return Message(
        id=event_id or EVENTS[app],
        kind=Kind.EVENT,
        type=type_ or f"{app}.event_added",
        space="space1",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=NOW,
        payload=payload,
    )


def _entry(
    entry_id: str,
    *,
    app: str = "gcal",
    data: dict[str, Any] | None = None,
    evidence_from: str | None = None,
    handles: tuple[Handle, ...] = (),
    text: str = "Play tennis with friends",
    category: str = "commitment",
) -> Entry:
    evidence = (Evidence(event_id=evidence_from, at=NOW, summary="seen"),) if evidence_from else ()
    return Entry(
        entry_id=entry_id,
        category=category,
        claim=Claim(text=text, data=data or {}),
        origin=Origin.APP,
        source_app=app,
        confidence=1.0,
        tier=Tier.SITUATION,
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
        evidence=evidence,
        handles=handles,
    )


def _handle(app: str, item_id: str, changeable: bool | None = None) -> Handle:
    return Handle(
        app=app, item_id=item_id, changeable=changeable, event_id=EVENTS[app], seen_at=NOW
    )


def test_a_new_entry_gets_its_apps_handle() -> None:
    entries: Entries = {"e1": _entry("e1", evidence_from=EVENTS["gcal"])}
    notes = attach_handles(entries, [_event("gcal", "g-1", writable=False)], (), [], now=NOW)
    [handle] = entries["e1"].handles
    assert (handle.app, handle.item_id, handle.changeable) == ("gcal", "g-1", False)
    assert handle.by == "own"
    assert handle.container == "Home"
    assert notes == ["handle: gcal g-1 on e1 (own)"]


def test_a_second_app_joins_a_legacy_entry_beside_its_implied_handle() -> None:
    """Point 7: an entry stored before handles keeps the handle its data implies."""
    old = _entry("e1", data={"id": "g-1", "changeable": False}, evidence_from=EVENTS["eventkit"])
    entries: Entries = {"e1": old}
    attach_handles(entries, [_event("eventkit", "ek-1", writable=True)], {"e1"}, [], now=NOW)
    handles = entries["e1"].handles
    assert [(h.app, h.item_id, h.changeable, h.by) for h in handles] == [
        ("gcal", "g-1", False, "own"),
        ("eventkit", "ek-1", True, "model"),
    ]
    assert can_change(entries["e1"], "eventkit")
    assert not can_change(entries["e1"], "gcal")
    assert can_change(entries["e1"], "inbox"), "an ask may offer the change one app can make"


def test_handles_of_a_legacy_entry_is_derived_never_stored() -> None:
    old = _entry("e1", data={"id": "g-1", "changeable": False})
    assert [(h.app, h.by) for h in handles_of(old)] == [("gcal", "legacy")]
    assert "handles" not in old.model_dump(mode="json")


def test_one_handle_one_entry_a_restated_item_moves_its_handle() -> None:
    entries: Entries = {
        "e1": _entry("e1", handles=(_handle("eventkit", "ek-1"),)),
        "e2": _entry(
            "e2", app="eventkit", evidence_from=EVENTS["eventkit"], text="Tennis at 23:30"
        ),
    }
    notes = attach_handles(entries, [_event("eventkit", "ek-1")], {"e1"}, [], now=NOW)
    assert entries["e1"].handles == ()
    assert [h.app for h in entries["e2"].handles] == ["eventkit"]
    assert notes == ["handle: eventkit ek-1 moved from e1 to e2"]


def test_a_removal_report_drops_the_apps_handle_only() -> None:
    both = (_handle("gcal", "g-1"), _handle("eventkit", "ek-1"))
    entries: Entries = {"e1": _entry("e1", handles=both)}
    removal = _event("eventkit", "ek-1", type_="eventkit.event_removed")
    notes = attach_handles(entries, [removal], {"e1"}, [], now=NOW)
    assert [h.app for h in entries["e1"].handles] == ["gcal"]
    assert entries["e1"].active, "the entry retires only as rule 10 allows"
    assert notes == ["handle: eventkit ek-1 gone from e1"]


def test_an_event_that_shaped_several_entries_attaches_to_none() -> None:
    entries: Entries = {
        "e1": _entry("e1", evidence_from=EVENTS["gcal"]),
        "e2": _entry(
            "e2", evidence_from=EVENTS["gcal"], category="relation", text="Plays with Ann"
        ),
    }
    notes = attach_handles(entries, [_event("gcal", "g-1")], (), [], now=NOW)
    assert entries["e1"].handles == entries["e2"].handles == ()
    assert notes == ["handle: gcal g-1 not attached: it shaped e1, e2"]


def test_how_a_handle_joined_comes_from_what_applied() -> None:
    entries: Entries = {"e1": _entry("e1", evidence_from=EVENTS["eventkit"])}
    applied = [Applied("reinforce", (), ("e1",), "same commitment as e1 by identity (work)")]
    attach_handles(entries, [_event("eventkit", "ek-1")], {"e1"}, applied, now=NOW)
    assert entries["e1"].handles[0].by == "identity"


def test_a_repository_item_named_by_its_id_keeps_one_entry() -> None:
    """#1279: a code report names its item, so the Core keeps one entry per repository item.

    The payload's ``id`` gives the app's handle on the entry its record landed on, which lets a
    later event about the same pull request take the update path (``_handle_update_redirect``)
    instead of adding a second entry. ``tests/api/test_entry_handles.py`` walks that end to end.
    """
    message = Message(
        id="01M5M83RV3GS1K968T2GWVKSKC",
        kind=Kind.EVENT,
        type="code.pr_updated",
        space="space1",
        source=Source(app="code", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"id": "o/r#7", "repo": "o/r", "number": 7, "kind": "pr", "state": "open"},
    )
    entries: Entries = {
        "e1": _entry("e1", app="code", category="episode", evidence_from=message.id)
    }

    notes = attach_handles(entries, [message], (), [], now=NOW)

    [handle] = entries["e1"].handles
    assert (handle.app, handle.item_id, handle.by) == ("code", "o/r#7", "own")
    assert notes == ["handle: code o/r#7 on e1 (own)"]


def _actor(app: str) -> Actor:
    return Actor(event_id=EVENTS[app], at=NOW, source_app=app, user=False)


def test_an_observe_of_a_handled_item_reinforces_the_entry_holding_it() -> None:
    """Point 3: no duplicate when the app restates its item."""
    entries: Entries = {"e1": _entry("e1", app="eventkit", handles=(_handle("eventkit", "ek-1"),))}
    records = (ExtractRecord(category="commitment", text="Tennis", asserted=True),)
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    assert len(entries) == 1
    [applied] = outcome.applied
    assert applied.verb == "reinforce"
    assert "the entry holding eventkit's handle ek-1" in applied.reason


def test_a_changed_report_of_an_apps_own_item_updates_its_entry() -> None:
    """#697: the handle says it is the one item, so its change is an update, not a second entry."""
    held = _entry("e1", app="eventkit", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": (_handle("eventkit", "ek-1"),)})}
    records = (
        ExtractRecord(
            category="commitment",
            text="Tennis at 23:30",
            data={"owner": "user", "what": "tennis 23:30"},
            asserted=True,
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    assert len(entries) == 1
    [applied] = outcome.applied
    assert applied.verb == "replace"
    assert applied.changed == ("e1",)
    assert entries["e1"].claim.text == "Tennis at 23:30"
    assert entries["e1"].claim.data["what"] == "tennis 23:30"
    assert applied.reason.startswith("overwrite: eventkit's handle ek-1 on e1")


def test_an_edited_item_keeps_its_id_and_leaves_the_version_a_reader_recorded_behind() -> None:
    """ID09: the edit lands on the entry the handle names, and a read of the old text goes stale.

    The re-report itself is #697's, pinned next door: ``e1`` is updated rather than duplicated, so
    the id stays. What that test cannot see is what a reader of the *old* text still holds. A read
    set records the version it read and the digest of the text it rendered, and both have to move
    when the text does - otherwise a decision that read ``tennis 22:15`` goes on being told its
    version is current and its digest matches, and a later lookup never learns to re-read.

    The actor is later than the entry's own last change on purpose. ``_entry`` and ``_actor`` both
    stand at ``NOW``, and a version only moves if the edit's instant is later, so with the shared
    builders this test would assert nothing and pass; the premise is asserted for that reason. The
    defect it is written against is real and lives one module over: ``changeability`` rewrites a
    claim's text (adding or removing #1092's read-only sentence) without stamping ``times``, so
    there the digest moves while the version does not.
    """
    held = _entry("e1", app="eventkit", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": (_handle("eventkit", "ek-1"),)})}
    view = EntryView(space="me", version=1, entries=entries)
    before_version = entry_version(entries["e1"])
    before_digest = render_digest(entries["e1"], view)
    before_preview = preview(entries["e1"])
    records = (
        ExtractRecord(
            category="commitment",
            text="Tennis at 23:30",
            data={"owner": "user", "what": "tennis 23:30"},
            asserted=True,
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    at = NOW + timedelta(minutes=3)
    actor = Actor(event_id=EVENTS["eventkit"], at=at, source_app="eventkit", user=False)
    # The premise: the report arrives after the entry's last change, so a version that moved is
    # the edit's doing and not an instant the fixture happened to share with it.
    assert actor.at > entries["e1"].times.last_changed
    outcome = apply_all(
        entries,
        [Pending(actor, observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    [applied] = outcome.applied
    assert applied.created == ()
    assert applied.changed == ("e1",)
    assert tuple(entries) == ("e1",)
    assert entries["e1"].claim.text == "Tennis at 23:30"
    assert preview(entries["e1"]) == "Tennis at 23:30"
    assert preview(entries["e1"]) != before_preview
    assert entry_version(entries["e1"]) > before_version
    assert render_digest(entries["e1"], view) != before_digest


def test_a_changed_profile_item_supersedes_its_entry() -> None:
    """A profile entry's change keeps the old claim in history: ``supersede``, not ``replace``."""
    data = {"person": "user", "dimension": "running time", "context": "regular", "value": "morning"}
    held = _entry("e1", app="eventkit", category="preference", data=data, text="Prefers mornings")
    entries: Entries = {
        "e1": held.model_copy(
            update={"tier": Tier.PROFILE, "handles": (_handle("eventkit", "ek-1"),)}
        )
    }
    records = (
        ExtractRecord(
            category="preference",
            text="Prefers evenings",
            data={**data, "value": "evening"},
            asserted=True,
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.8}, reason="new")
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    [applied] = outcome.applied
    assert applied.verb == "supersede"
    [made] = applied.created
    assert entries["e1"].lifecycle.state == "retired"
    assert entries["e1"].lifecycle.replaced_by == made
    assert entries[made].tier is Tier.PROFILE
    assert entries[made].claim.text == "Prefers evenings"
    assert entries[made].has_link(LinkKind.DERIVED_FROM, "e1")


def test_a_changed_report_the_app_does_not_assert_is_still_a_new_claim() -> None:
    """Rule 4: only the app's own record may overwrite it; content it merely carries may not."""
    held = _entry("e1", app="eventkit", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": (_handle("eventkit", "ek-1"),)})}
    records = (
        ExtractRecord(
            category="commitment", text="Tennis", data={"owner": "user", "what": "tennis 23:30"}
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    assert len(entries) == 2


def test_a_changed_report_of_another_apps_record_is_still_a_new_claim() -> None:
    """Rule 5, ADR-0046 point 5: another app's handle is not a licence to rewrite the claim."""
    held = _entry("e1", app="gcal", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": (_handle("eventkit", "ek-1"),)})}
    records = (
        ExtractRecord(
            category="commitment",
            text="Tennis at 23:30",
            data={"owner": "user", "what": "tennis 23:30"},
            asserted=True,
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    assert len(entries) == 2
    [applied] = outcome.applied
    assert applied.verb == "observe"


def test_a_changed_report_of_an_item_another_app_addresses_stays_a_new_claim() -> None:
    """Two apps reporting one item differently disagree: that is the model's and rule 11's call."""
    both = (_handle("gcal", "g-1"), _handle("eventkit", "ek-1"))
    held = _entry("e1", app="gcal", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": both})}
    records = (
        ExtractRecord(
            category="commitment",
            text="Tennis at 23:30",
            data={"owner": "user", "what": "tennis 23:30"},
            asserted=True,
        ),
    )
    observe = VerbApplication(verb="observe", args={"record": 0, "confidence": 0.9}, reason="new")
    outcome = apply_all(
        entries,
        [Pending(_actor("gcal"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["gcal"]: ("gcal", "g-1")},
    )
    assert len(entries) == 2
    [applied] = outcome.applied
    assert applied.verb == "observe"


def test_a_changed_report_with_a_link_stays_a_new_claim() -> None:
    """Neither update verb carries a link, so a linked creation keeps its own entry."""
    held = _entry("e1", app="eventkit", data={"owner": "user", "what": "tennis 22:15"})
    entries: Entries = {"e1": held.model_copy(update={"handles": (_handle("eventkit", "ek-1"),)})}
    records = (
        ExtractRecord(
            category="commitment",
            text="Tennis at 23:30",
            data={"owner": "user", "what": "tennis 23:30"},
            asserted=True,
        ),
    )
    observe = VerbApplication(
        verb="observe",
        args={"record": 0, "confidence": 0.9, "links": [{"kind": "part_of", "to": "e1"}]},
        reason="new",
    )
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    assert len(entries) == 2
    [applied] = outcome.applied
    assert applied.verb == "observe"


def test_rule_20_lands_a_dropped_record_on_another_apps_entry_of_the_same_identity() -> None:
    """Point 4: rule 20 finds the same thing by identity instead of making a duplicate."""
    data = {"subject": "tennis", "attribute": "start"}
    entries: Entries = {"e1": _entry("e1", category="fact", data=data, text="Tennis at 22:15")}
    records = (ExtractRecord(category="fact", text="Tennis", data=data, asserted=True),)
    wrong = VerbApplication(
        verb="reinforce", args={"entry": "01NOSUCHENTRY", "record": 0}, reason="same event"
    )
    outcome = apply_all(
        entries,
        [Pending(_actor("eventkit"), wrong, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
    )
    assert len(entries) == 1
    landed = outcome.applied[-1]
    assert (landed.verb, landed.changed) == ("reinforce", ("e1",))
    assert landed.reason.startswith("rule 20:")


def test_the_read_only_sentence_leaves_when_another_app_may_change_the_item() -> None:
    """Point 7: Google's read-only copy stays on its handle; the claim no longer says PPMA
    cannot change an item EventKit may change, and the Commander's view does not put it back."""
    entries: Entries = {"e1": _entry("e1", data={"id": "g-1"}, evidence_from=EVENTS["gcal"])}
    google = _event("gcal", "g-1", writable=False)
    attach_handles(entries, [google], (), [], now=NOW)
    mark_unchangeable(entries, [google])
    assert READ_ONLY in entries["e1"].claim.text

    mac = _event("eventkit", "ek-1", writable=True)
    entries["e1"] = entries["e1"].model_copy(
        update={"evidence": (Evidence(event_id=mac.id, at=NOW, summary="seen"),)}
    )
    notes = attach_handles(entries, [mac], {"e1"}, [], now=NOW)
    assert "changeable: e1 may be changed through another app" in notes
    assert READ_ONLY not in entries["e1"].claim.text

    from ppma.core.changeability import report_of

    reports = [report for report in (report_of(google), report_of(mac)) if report is not None]
    apply_newest(entries, reports)
    assert READ_ONLY not in entries["e1"].claim.text
    by_app = {handle.app: handle.changeable for handle in entries["e1"].handles}
    assert by_app == {"gcal": False, "eventkit": True}


# ---------------------------------------------------------------- #1333 (review of #1331)


def test_an_item_reported_under_a_new_id_replaces_its_apps_handle() -> None:
    """#1333 F1: one handle per app per entry, so a stale id never decides."""
    old = _handle("eventkit", "ek-old", changeable=False)
    entries: Entries = {"e1": _entry("e1", evidence_from=EVENTS["eventkit"], handles=(old,))}
    attach_handles(entries, [_event("eventkit", "ek-new", writable=True)], {"e1"}, [], now=NOW)
    assert [(h.app, h.item_id, h.changeable) for h in entries["e1"].handles] == [
        ("eventkit", "ek-new", True)
    ]
    assert can_change(entries["e1"], "eventkit")


def test_the_sentence_leaves_when_the_first_apps_own_handle_becomes_writable() -> None:
    """#1333 F2: the sentence was stamped from EventKit's read-only copy; Google's own handle
    may change the item, so the claim must not say PPMA cannot."""
    stamped = _entry(
        "e1",
        data={"id": "g-1", "changeable": False, "ppma": False},
        evidence_from=EVENTS["gcal"],
        handles=(_handle("eventkit", "ek-1", changeable=False),),
        text=f"Play tennis with friends. {READ_ONLY}.",
    )
    entries: Entries = {"e1": stamped}
    notes = attach_handles(entries, [_event("gcal", "g-1", writable=True)], {"e1"}, [], now=NOW)
    assert READ_ONLY not in entries["e1"].claim.text
    assert entries["e1"].claim.data.get("changeable") is not False
    assert "changeable: e1 may be changed through another app" in notes


def test_the_handle_redirect_keeps_an_observe_that_contradicts() -> None:
    """#1333 F4: a contradiction the model links stays an observe, as the identity redirect
    keeps it (#697), so rule 11 can mark the challenge."""
    held = _entry("e1", app="eventkit", handles=(_handle("eventkit", "ek-1"),))
    said = _entry("u1", text="Tennis is cancelled").model_copy(
        update={"origin": Origin.USER, "source_app": None}
    )
    entries: Entries = {"e1": held, "u1": said}
    records = (ExtractRecord(category="commitment", text="Tennis", asserted=True),)
    observe = VerbApplication(
        verb="observe",
        args={"record": 0, "confidence": 0.9, "links": [{"kind": "contradicts", "to": "u1"}]},
        reason="the app still has it",
    )
    apply_all(
        entries,
        [Pending(_actor("eventkit"), observe, records)],
        verbs=VERBS,
        categories=CATEGORIES,
        ids=counter_ids(),
        items={EVENTS["eventkit"]: ("eventkit", "ek-1")},
    )
    created = [entry for entry_id, entry in entries.items() if entry_id not in ("e1", "u1")]
    assert len(created) == 1
    assert [(link.kind.value, link.to) for link in created[0].links] == [("contradicts", "u1")]


def test_a_handle_of_unknown_writability_clears_the_sentence_too() -> None:
    """#1335 review F1: ``changeable=None`` may change the item, as ``can_change`` reads it, so
    the claim must not keep saying PPMA cannot."""
    stamped = _entry(
        "e1",
        data={"id": "g-1", "changeable": False, "ppma": False},
        evidence_from=EVENTS["eventkit"],
        handles=(_handle("gcal", "g-1", changeable=False),),
        text=f"Play tennis with friends. {READ_ONLY}.",
    )
    entries: Entries = {"e1": stamped}
    attach_handles(entries, [_event("eventkit", "ek-1")], {"e1"}, [], now=NOW)
    assert entries["e1"].handles[-1].changeable is None
    assert READ_ONLY not in entries["e1"].claim.text
    assert can_change(entries["e1"], "eventkit")
