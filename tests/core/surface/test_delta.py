"""Change-stating deltas (ADR-0041 point 3): what changed, said once, in stable bytes."""

from ppma.core.surface.delta import entry_delta, render_delta
from ppma.core.surface.entry import Claim, Entries, LinkKind
from ppma.core.surface.primitives import (
    add_evidence,
    add_link,
    retire,
    set_claim,
    set_confidence,
)
from tests.core.surface.helpers import add, app_actor, at, core_actor


def _goal(entries: Entries) -> None:
    add(
        entries,
        core_actor(),
        entry_id="g1",
        category="goal",
        text="Ship the report by 21 October",
        data={"deadline": "2026-10-21", "owner": "me"},
    )


def test_a_changed_value_states_what_it_replaced() -> None:
    entries: Entries = {}
    _goal(entries)
    before = entries["g1"]
    set_claim(
        entries,
        core_actor(when=at(1)),
        "g1",
        Claim(text="Ship the report by 24 October", data={"deadline": "2026-10-24", "owner": "me"}),
    )
    delta = entry_delta(before, entries["g1"])
    assert delta is not None
    assert delta.kind == "changed"
    assert [(c.field, c.now, c.was) for c in delta.changes] == [
        ("text", "Ship the report by 24 October", "Ship the report by 21 October"),
        ("data.deadline", "2026-10-24", "2026-10-21"),
    ]
    text = render_delta(7, [delta])
    assert text.startswith("Committed change #7:\n- entry g1 (goal): ")
    assert 'data.deadline is now "2026-10-24" (was "2026-10-21")' in text


def test_reinforcement_is_not_a_change() -> None:
    entries: Entries = {}
    _goal(entries)
    before = entries["g1"]
    add_evidence(entries, app_actor(when=at(2)), "g1", "seen again")
    set_confidence(entries, core_actor(when=at(3)), "g1", 0.95)
    assert entry_delta(before, entries["g1"]) is None


def test_a_new_link_is_a_change() -> None:
    entries: Entries = {}
    _goal(entries)
    add(entries, core_actor(), entry_id="x9", text="The report")
    before = entries["g1"]
    add_link(entries, core_actor(when=at(1)), "g1", LinkKind.ABOUT, "x9")
    delta = entry_delta(before, entries["g1"])
    assert delta is not None
    assert [c.field for c in delta.changes] == ["links"]


def test_added_retired_and_removed() -> None:
    entries: Entries = {}
    _goal(entries)
    added = entry_delta(None, entries["g1"])
    assert added is not None
    assert added.kind == "added"
    assert added.entry is not None
    assert "confidence" not in added.entry
    before = entries["g1"]
    retire(entries, core_actor(when=at(1)), "g1", "done")
    retired = entry_delta(before, entries["g1"])
    assert retired is not None
    assert retired.kind == "retired"
    assert retired.reason == "done"
    assert 'was retired: "done"' in render_delta(3, [retired])
    removed = entry_delta(before, None)
    assert removed is not None
    assert removed.kind == "removed"
    assert entry_delta(None, None) is None
    assert entry_delta(None, entries["g1"]) is None


def test_render_is_deterministic_whatever_the_order() -> None:
    entries: Entries = {}
    _goal(entries)
    add(entries, core_actor(), entry_id="a1", text="Weight 78 kg")
    one = entry_delta(None, entries["a1"])
    two = entry_delta(None, entries["g1"])
    assert one is not None
    assert two is not None
    assert render_delta(5, [two, one]) == render_delta(5, [one, two])
    assert render_delta(5, [one, two]).index("a1") < render_delta(5, [one, two]).index("g1")
    assert render_delta(6, []) == "Committed change #6:\n- nothing on this surface changed"


def test_a_bool_that_becomes_a_number_or_a_dropped_null_is_a_change() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="f1", text="Flag", data={"done": False, "note": None})
    before = entries["f1"]
    set_claim(entries, core_actor(when=at(1)), "f1", Claim(text="Flag", data={"done": 0}))
    delta = entry_delta(before, entries["f1"])
    assert delta is not None
    assert [(c.field, c.now, c.was) for c in delta.changes] == [
        ("data.done", 0, False),
        ("data.note", None, None),
    ]
    assert "data.note is now absent (was null)" in render_delta(1, [delta])


def test_the_same_number_as_int_or_float_is_not_a_change() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="n1", text="Count", data={"count": 3, "items": [1, True]})
    before = entries["n1"]
    later = {"count": 3.0, "items": [1.0, True]}
    set_claim(entries, core_actor(when=at(1)), "n1", Claim(text="Count", data=later))
    assert entry_delta(before, entries["n1"]) is None
    flipped = {"count": 3.0, "items": [1, 1]}
    set_claim(entries, core_actor(when=at(2)), "n1", Claim(text="Count", data=flipped))
    delta = entry_delta(before, entries["n1"])
    assert delta is not None
    assert [c.field for c in delta.changes] == ["data.items"]
