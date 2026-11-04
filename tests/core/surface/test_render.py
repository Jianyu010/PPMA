"""Surfaces: the threshold split and a rendering that never shows the evidence (spec §5, §14.6)."""

import json

from ppma.core.surface.entry import Entries, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import add_evidence, add_link, retire
from ppma.core.surface.render import (
    DEFAULT_THRESHOLD,
    OpenWorkItem,
    estimate_tokens,
    render_entry,
    render_surface,
    split,
)
from tests.core.surface.helpers import T0, add, app_actor, at, core_actor

SECRET_SUMMARY = "EVIDENCE-SUMMARY-MUST-NOT-RENDER"
SECRET_EVENT = "EVENT-ID-MUST-NOT-RENDER"


def _space() -> Entries:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="hi", confidence=0.9, tier=Tier.PROFILE)
    add(entries, core_actor(), entry_id="edge", confidence=0.5)
    add(entries, core_actor(), entry_id="low", confidence=0.49, until=at(24))
    add(entries, core_actor(), entry_id="gone", confidence=0.9)
    retire(entries, core_actor(), "gone", "settled")
    add(
        entries,
        app_actor("health"),
        entry_id="goal",
        category="goal",
        text="70 kg by Dec 31",
        confidence=0.3,
        tier=Tier.PROFILE,
        origin=Origin.APP,
        source_app="health",
    )
    for entry_id in entries:
        if entries[entry_id].active:
            add_evidence(
                entries,
                app_actor("diet", event_id=SECRET_EVENT, when=at(1)),
                entry_id,
                SECRET_SUMMARY,
            )
    add_link(entries, core_actor(when=at(2)), "low", LinkKind.ABOUT, "goal")
    return entries


def test_split_by_default_threshold_keeps_only_active_entries() -> None:
    external, internal = split(_space().values(), {}, {})
    assert [e.entry_id for e in external] == ["hi", "edge", "goal"]
    assert [e.entry_id for e in internal] == ["low"]
    assert DEFAULT_THRESHOLD == 0.5


def test_split_honours_a_per_category_threshold() -> None:
    external, internal = split(_space().values(), {"fact": 0.95, "goal": 0.2}, {})
    assert [e.entry_id for e in external] == ["goal"]
    assert [e.entry_id for e in internal] == ["hi", "edge", "low"]


def test_render_entry_shows_the_entry_and_counts_the_evidence() -> None:
    entries = _space()
    rendered = render_entry(entries["low"])
    assert rendered == {
        "id": "low",
        "category": "fact",
        "text": "Weight 78.4 kg",
        "data": {},
        "origin": "inferred",
        "confidence": 0.49,
        "tier": "situation",
        "until": at(24).isoformat(),
        "links": [{"kind": "about", "to": "goal"}],
        "evidence_count": 1,
        "first_seen": T0.isoformat(),
        "last_seen": at(1).isoformat(),
        "last_changed": at(2).isoformat(),
    }
    goal = render_entry(entries["goal"])
    assert goal["source_app"] == "health"
    assert "until" not in goal
    assert "open_work" not in goal
    assert "evidence" not in goal


def test_render_entry_lists_open_work() -> None:
    entries = _space()
    work = [
        OpenWorkItem(
            kind="command",
            id="c1",
            title="calendar.add_block",
            status="answered",
            answer={"accepted": True},
            since=at(3),
        ),
        OpenWorkItem(kind="plan", id="p1", title="ECG 3x/day", status="active", since=at(4)),
    ]
    rendered = render_entry(entries["low"], work)
    assert rendered["open_work"] == [
        {
            "kind": "command",
            "id": "c1",
            "title": "calendar.add_block",
            "status": "answered",
            "answer": {"accepted": True},
            "since": at(3).isoformat(),
        },
        {
            "kind": "plan",
            "id": "p1",
            "title": "ECG 3x/day",
            "status": "active",
            "answer": None,
            "since": at(4).isoformat(),
        },
    ]


def test_render_entry_can_leave_the_answer_to_the_asks_open_work_block() -> None:
    # #2296: a decide ask carries each open record once in OPEN_WORK; its surface's per-entry
    # open work is a pointer, so one record about hundreds of entries cannot repeat its answer.
    entries = _space()
    answer = {"reply": "the app's own words"}
    work = [
        OpenWorkItem(
            kind="dispatch", id="d1", title="look", status="answered", answer=answer, since=at(3)
        )
    ]
    rendered = render_entry(entries["low"], work, work_answers=False)
    assert rendered["open_work"] == [
        {
            "kind": "dispatch",
            "id": "d1",
            "title": "look",
            "status": "answered",
            "since": at(3).isoformat(),
        }
    ]
    assert render_entry(entries["low"], work)["open_work"] == [
        {
            "kind": "dispatch",
            "id": "d1",
            "title": "look",
            "status": "answered",
            "answer": answer,
            "since": at(3).isoformat(),
        }
    ]


def test_render_surface_can_render_open_work_as_a_pointer() -> None:
    entries = _space()
    external, internal = split(entries.values(), {}, {})
    answer = {"reply": "ANSWER-MUST-NOT-REPEAT"}
    work = {
        entry.entry_id: [
            OpenWorkItem(
                kind="dispatch",
                id="d1",
                title="look",
                status="answered",
                answer=answer,
                since=at(3),
            )
        ]
        for entry in (*external, *internal)
    }
    for surface in (external, internal):
        assert answer["reply"] not in render_surface(surface, work, work_answers=False)
        assert answer["reply"] in render_surface(surface, work)


def test_render_surface_is_creation_ordered_without_any_replica() -> None:
    entries = _space()
    external, internal = split(entries.values(), {}, {})
    work = {"low": [OpenWorkItem(kind="dispatch", id="d1", title="look", status="open", since=T0)]}
    for surface in (external, internal, list(reversed(external))):
        text = render_surface(surface, work)
        assert SECRET_SUMMARY not in text
        assert SECRET_EVENT not in text
        assert "evidence_count" in text
        parsed = json.loads(text)
        expected = sorted(surface, key=lambda entry: (entry.times.first_seen, entry.entry_id))
        assert [item["id"] for item in parsed] == [entry.entry_id for entry in expected]
        assert all("evidence" not in item for item in parsed)
    assert render_surface(external, work) == render_surface(list(reversed(external)), work)
    assert render_surface([], {}) == "[]"
    assert json.loads(render_surface(internal, work))[0]["open_work"][0]["id"] == "d1"


def test_later_surface_entry_keeps_existing_serialized_prefix() -> None:
    """Creation time beats an earlier-sorting id, preserving the useful cache prefix (#783)."""
    entries = _space()
    original, _ = split(entries.values(), {}, {})
    before = render_surface(list(reversed(original)), {})

    # This id sorts before older ids alphabetically, but is created later.
    add(entries, core_actor(when=at(10)), entry_id="aaa", confidence=0.9)
    updated, _ = split(entries.values(), {}, {})
    after = render_surface(list(reversed(updated)), {})

    assert after.startswith(before[:-2] + ",\n")
    assert [item["id"] for item in json.loads(after)] == [
        *[item["id"] for item in json.loads(before)],
        "aaa",
    ]


def test_estimate_tokens_rounds_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("x" * 64_000 * 4) == 64_000
    assert Link(kind=LinkKind.ABOUT, to="x").to == "x"


def test_a_bare_hold_is_on_no_surface_until_something_else_is_true() -> None:
    # #1107: a commitment that is only an app's "nobody holds it" report is a bare hold: rule 15
    # reads it, no surface shows it. Anything else true about it brings it back.
    from ppma.core.surface.entry import EventSource, Hold
    from ppma.core.surface.render import is_bare_hold, on_surface, split
    from tests.core.surface.helpers import T0, add, app_actor

    work = "gmail://thread/abc"
    entries: Entries = {}
    created = add(
        entries,
        app_actor("gmail"),
        entry_id="m1",
        category="commitment",
        text="A newsletter",
        data={"work": work},
        confidence=1.0,
        origin=Origin.APP,
        source_app="gmail",
    )
    hold = Hold(work=work, holder="none", strength="hard", event_id="e1", held_since=T0)
    bare = created.model_copy(
        update={"hold": hold, "shaped_by": (EventSource(app="gmail", type="app.holder"),)}
    )
    assert is_bare_hold(bare, ())
    assert bare.active
    assert not on_surface(bare, ())
    assert split([bare], {}, {}) == ([], [])

    shaped = bare.model_copy(
        update={
            "shaped_by": (
                EventSource(app="gmail", type="app.holder"),
                EventSource(app="gmail", type="gmail.message_received"),
            )
        }
    )
    held = bare.model_copy(update={"hold": hold.model_copy(update={"holder": "user"})})
    offered = bare.model_copy(update={"hold": hold.model_copy(update={"offered": True})})
    claimed = bare.model_copy(update={"hold": hold.model_copy(update={"claim": "c1"})})
    unknown_source = bare.model_copy(update={"shaped_by": None})
    for visible in (shaped, held, offered, claimed, unknown_source):
        assert not is_bare_hold(visible, ())
        assert split([visible], {}, {}) == ([visible], [])

    # #1112 F3: open work hanging on it (a question about the thread) keeps it shown.
    from ppma.core.surface.render import OpenWorkItem

    asked = OpenWorkItem(kind="command", id="c1", title="Ask", status="sent", since=T0)
    assert not is_bare_hold(bare, [asked])
    assert split([bare], {}, {"m1": [asked]}) == ([bare], [])
    # #1112 F4: a plan alone does not count; the Ingestor's open work holds no plans.
    plan = OpenWorkItem(kind="plan", id="p1", title="Plan", status="active", since=T0)
    assert is_bare_hold(bare, [plan])


def test_open_work_of_a_snapshot_reads_only_open_work_records() -> None:
    # #1112 F9: the exporter judges bareness with the open work of its own snapshot.
    from types import SimpleNamespace

    from ppma.core.ingestor.surfaces import open_work_of

    def rec(key: str, **value: object) -> SimpleNamespace:
        return SimpleNamespace(key=key, value=value)

    since = T0.isoformat()
    found = open_work_of(
        [
            rec("surface/entries/m1", kind="command"),
            rec(
                "surface/work/c1",
                kind="command",
                id="c1",
                title="Ask",
                status="sent",
                issued_at=since,
                about=["m1"],
            ),
            rec(
                "surface/work/c2",
                kind="command",
                id="c2",
                title="Old",
                status="settled",
                issued_at=since,
                about=["m1"],
            ),
        ]
    )
    assert [item.id for item in found["m1"]] == ["c1"]
