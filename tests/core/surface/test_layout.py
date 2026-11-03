"""The stable, append-only surface layout (#677): the base holds, the changes append.

``render_surface`` rewrote an OLD entry's line in place, so every token after it was a cache
miss. ``StableSurface`` instead keeps the last base verbatim and appends what changed since
under a fixed separator, as a log a later line for an id overrides; only an idle gap, a log
that has cost one rebase, or a log larger than its base rebases. These tests
pin the byte-level contract: a rebase is ``render_surface`` exactly, an extension is the base
plus a separator plus a second list, and nothing already sent ever moves.
"""

from datetime import datetime, timedelta

import pytest

from ppma.core.surface.entry import Entries, Entry, EventSource, Link, LinkKind, Origin
from ppma.core.surface.layout import (
    APPENDED,
    COSTLY,
    FIRST,
    FLUSH,
    IDLE,
    IDLE_REBASE,
    LEFT,
    LONG_LOG,
    SEPARATOR,
    SETTLED,
    SURFACE_EXTERNAL,
    SURFACE_INTERNAL,
    LayoutRender,
    StableSurface,
    SurfaceLayouts,
    removal_marker,
)
from ppma.core.surface.primitives import Actor, retire, set_confidence
from ppma.core.surface.render import (
    OpenWorkItem,
    entry_line,
    estimate_tokens,
    render_surface,
    split,
)
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT2,
    SPACE,
    build,
    entry,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    write,
)
from tests.core.surface.helpers import add, at, core_actor

pytestmark = pytest.mark.anyio

LONG = (
    "a steady week of morning runs, team lunches, evening reading and the odd errand, "
    "all of it worth a line on the surface"
)
"""Entry text long enough that one changed line stays well under a base of many entries."""

IDS = tuple(f"e{number:02d}" for number in range(1, 17))


def _entries(ids: tuple[str, ...] = IDS, confidence: float = 0.9, text: str = LONG) -> Entries:
    """Entries in a fixed creation order, one hour apart, all on one side of the split."""
    entries: Entries = {}
    for index, entry_id in enumerate(ids, 1):
        add(
            entries,
            core_actor(when=at(index)),
            entry_id=entry_id,
            text=f"{entry_id}: {text}",
            confidence=confidence,
        )
    return entries


def _at(minute: float) -> datetime:
    """A render time after every entry was first seen, minutes apart."""
    return at(len(IDS) + 8) + timedelta(minutes=minute)


def _sides(entries: Entries) -> tuple[list[Entry], list[Entry]]:
    """The entries by surface side, as ``Surfaces.split`` divides them."""
    return split(entries.values(), {}, {})


def _render(layout: StableSurface, entries: Entries, *, minute: float) -> str:
    """The external side through the layout, as a full-surface ask renders it."""
    return layout.render(_sides(entries)[0], {}, _at(minute))


def _changes_of(rendered: str) -> tuple[str, str]:
    """``(base, changes)``: the text before the separator and the second list after it."""
    base, separator, changes = rendered.partition(f"\n{SEPARATOR}\n")
    assert separator, f"no changes section in:\n{rendered}"
    return base, changes


def test_first_render_is_the_plain_one_and_an_unchanged_second_is_byte_identical() -> None:
    entries = _entries()
    layout = StableSurface()
    first = _render(layout, entries, minute=0)
    assert first == render_surface(_sides(entries)[0], {})
    assert _render(layout, entries, minute=1) == first
    empty = StableSurface()
    assert empty.render([], {}, _at(0)) == "[]" == render_surface([], {})


def test_a_changed_old_entry_appears_once_after_the_separator_on_top_of_the_base() -> None:
    entries = _entries()
    layout = StableSurface()
    first = _render(layout, entries, minute=0)
    old = entry_line(entries["e02"])
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)

    second = _render(layout, entries, minute=1)

    base, changes = _changes_of(second)
    assert base == first, "the base is byte-identical to the first render"
    changed = entry_line(entries["e02"])
    assert changes.count(changed) == 1, "the changed line appears once, after the separator"
    assert changed not in base
    assert old in base, "the base keeps the line as it was at base time"


def test_a_new_entry_appends_after_the_separator_without_touching_the_base() -> None:
    entries = _entries()
    layout = StableSurface()
    first = _render(layout, entries, minute=0)

    add(
        entries,
        core_actor(when=at(len(IDS) + 1)),
        entry_id="e99",
        text=f"e99: {LONG}",
        confidence=0.9,
    )
    second = _render(layout, entries, minute=1)

    base, changes = _changes_of(second)
    assert base == first
    assert entry_line(entries["e99"]) in changes


def test_an_entry_that_left_the_surface_appends_a_removal_marker_and_keeps_the_base() -> None:
    # #1387: a departure no longer rebases (it reset every task's cached prompt, #1380). The old
    # line stays in the base, a marker replaces it, and ``held`` still names the id, so the
    # ask's labels keep covering that line (ADR-0033, #1056 F5).
    entries = _entries()
    layout = StableSurface()
    first = _render(layout, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    assert SEPARATOR in _render(layout, entries, minute=1)

    retire(entries, core_actor(when=_at(2)), "e03", "settled")
    third = _render(layout, entries, minute=2)

    base, changes = _changes_of(third)
    assert base == first
    assert changes.endswith(f"{removal_marker('e03')}\n]")
    assert entry_line(entries["e02"]) in changes
    assert layout.last_reason == APPENDED
    assert "e03" in layout.held()
    assert _render(layout, entries, minute=3) == third, "a marker is sent once, then held"


def test_a_record_challenged_by_a_correction_appends_its_mark_and_keeps_the_base() -> None:
    """#1143: the ``challenged`` mark changes an OLD record's line without touching it; the
    line it gets is appended after the separator, the base stays as it was (#677)."""
    entries = _entries()
    app = Actor(event_id="ev1", at=at(1), source_app="eventkit", user=False)
    add(
        entries,
        app,
        entry_id="cal1",
        text="Tennis 16:30",
        confidence=1.0,
        origin=Origin.APP,
        source_app="eventkit",
    )
    layout = StableSurface()
    first = _render(layout, entries, minute=0)
    user = Actor(
        event_id="u1",
        at=_at(1),
        source_app=None,
        user=True,
        sources=(EventSource(app="inbox", type="user.correction"),),
    )
    add(
        entries,
        user,
        entry_id="mine",
        text="Tennis is at 17:30",
        confidence=1.0,
        origin=Origin.USER,
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )

    second = _render(layout, entries, minute=1)

    base, changes = _changes_of(second)
    assert base == first
    marked = next(line for line in changes.splitlines() if '"id": "cal1"' in line)
    assert '"challenged": {"by": "mine"' in marked
    assert entry_line(entries["cal1"]) in base, "the base keeps the record's unmarked line"


def test_successive_changes_to_different_entries_only_append() -> None:
    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    second = _render(layout, entries, minute=1)
    set_confidence(entries, core_actor(when=_at(2)), "e07", 0.95)

    third = _render(layout, entries, minute=2)

    # Everything up to and including e02's changed line survives; e07's line is appended after
    # it. Only the closing bracket of the second render's changes list is rewritten.
    assert third.startswith(second[:-2])
    assert entry_line(entries["e07"]) in third
    assert third.index(entry_line(entries["e02"])) < third.index(entry_line(entries["e07"]))


def test_a_second_change_to_the_same_entry_appends_and_the_later_line_wins() -> None:
    # The log is append-only: a re-changed entry gets a new line, never an edit of its earlier
    # one, so the section's own prefix stays cached too (#677).
    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    second = _render(layout, entries, minute=1)
    earlier = entry_line(entries["e02"])
    set_confidence(entries, core_actor(when=_at(2)), "e02", 0.6)

    third = _render(layout, entries, minute=2)

    later = entry_line(entries["e02"])
    assert third.startswith(second[:-2])
    assert third.index(earlier) < third.index(later)
    assert "replaces every earlier line with the same id" in SEPARATOR


def test_an_entry_back_at_its_base_line_appends_that_line_again() -> None:
    entries = _entries()
    layout = StableSurface()
    first = _render(layout, entries, minute=0)
    entries["e02"] = entries["e02"].model_copy(update={"confidence": 0.95})
    second = _render(layout, entries, minute=1)

    entries["e02"] = entries["e02"].model_copy(update={"confidence": 0.9})
    third = _render(layout, entries, minute=2)

    base, changes = _changes_of(third)
    assert base == first
    assert third.startswith(second[:-2]), "the revert is appended, never an edit"
    assert changes.rstrip("\n]").endswith(entry_line(entries["e02"]))


def test_an_idle_gap_rebases_to_the_plain_rendering() -> None:
    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)

    late = layout.render(_sides(entries)[0], {}, _at(0) + IDLE_REBASE + timedelta(minutes=1))

    assert late == render_surface(_sides(entries)[0], {})
    assert SEPARATOR not in late

    # The boundary itself is not idle: exactly ``idle_rebase`` later the base still extends.
    edge = StableSurface()
    edge.render(_sides(entries)[0], {}, _at(0))
    set_confidence(entries, core_actor(when=_at(1)), "e05", 0.95)
    assert SEPARATOR in edge.render(_sides(entries)[0], {}, _at(0) + IDLE_REBASE)


def test_a_changes_log_larger_than_its_base_rebases() -> None:
    entries = _entries(("e1", "e2"))
    layout = StableSurface()
    layout.render(_sides(entries)[0], {}, _at(0))
    entries["e1"] = entries["e1"].model_copy(
        update={"claim": entries["e1"].claim.model_copy(update={"text": "noise " * 400})}
    )

    second = layout.render(_sides(entries)[0], {}, _at(1))

    assert second == render_surface(_sides(entries)[0], {})
    assert SEPARATOR not in second


def test_the_base_rebases_once_resending_the_log_has_cost_one_rebase() -> None:
    # Rent or buy: every ask re-sends the log at the cached price; a rebase sends everything
    # once at the uncached price, ``price_ratio`` times dearer per token.
    entries = _entries()
    # Both layouts take their base from the surface before the change, then every later render
    # of either sees the changed ``entries``: the same inputs, two price ratios.
    original = dict(entries)
    layout = StableSurface(price_ratio=2.0)
    patient = StableSurface(price_ratio=10.0)
    _render(layout, entries, minute=0)
    patient.render(_sides(original)[0], {}, _at(0))
    base = layout.base_tokens
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    renders = []
    for minute in range(1, 60):
        rendered = _render(layout, entries, minute=minute)
        renders.append(rendered)
        if SEPARATOR not in rendered:
            break
        assert layout.carried < 2.0 * base
    else:
        pytest.fail("the log never rebased")
    assert renders[-1] == render_surface(_sides(entries)[0], {})
    assert len(renders) > 2, "the log is kept while it is cheaper than a rebase"
    # A ratio like OpenAI's keeps the same log far longer before buying a rebase.
    kept = sum(
        SEPARATOR in patient.render(_sides(entries)[0], {}, _at(minute))
        for minute in range(1, len(renders) + 1)
    )
    assert kept == len(renders)


J = "ingest.jurisdiction"


def test_each_space_and_label_keeps_its_own_layout() -> None:
    layouts = SurfaceLayouts()
    entries = _entries()
    low = _entries(confidence=0.2)
    external_a = layouts.render("s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(0), task=J)
    assert external_a == render_surface(_sides(entries)[0], {})
    internal_a = layouts.render("s1", SURFACE_INTERNAL, _sides(low)[1], {}, _at(0), task=J)
    assert internal_a == render_surface(_sides(low)[1], {})
    other = _entries(("z1", "z2"))
    external_b = layouts.render("s2", SURFACE_EXTERNAL, _sides(other)[0], {}, _at(0), task=J)
    assert external_b == render_surface(_sides(other)[0], {})

    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    again_external_a = layouts.render(
        "s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(1), task=J
    )
    assert SEPARATOR in again_external_a
    assert again_external_a.startswith(external_a)
    # Neither the internal surface of the same space nor another space saw any of it.
    assert layouts.render("s1", SURFACE_INTERNAL, _sides(low)[1], {}, _at(1), task=J) == internal_a
    assert (
        layouts.render("s2", SURFACE_EXTERNAL, _sides(other)[0], {}, _at(1), task=J) == external_b
    )


async def test_two_events_in_a_row_the_second_jurisdiction_ask_extends_the_firsts_base() -> None:
    """Through the Ingestor with a FakeAgent: the second ``ingest.jurisdiction`` ask's
    ``SURFACE_EXTERNAL`` starts with the first ask's whole base text, and the entry the first
    event created rides in the changes section."""
    script = {
        "ingest.gate": gate("digest", ("fact",), "worth digesting"),
        "ingest.extract": extract(record("fact", "Lunch of 1200 kcal")),
        "ingest.jurisdiction": jurisdiction(observe(0, confidence=0.8)),
    }
    layouts = SurfaceLayouts()
    ingestor, agent, state = build(script, layouts=layouts)
    await seed(state, *[entry(f"s{n:02d}", text=f"Seeded note {n}: {LONG}") for n in range(1, 17)])

    def surface_of(task: str, seen: int) -> str:
        asks = [r for r in agent.requests[seen:] if r.task == task]
        return next(b.content for b in asks[0].context if b.label == SURFACE_EXTERNAL)

    seen = len(agent.requests)
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    first = surface_of("ingest.jurisdiction", seen)
    # The facade commits the proposal; mirror it so the second event sees the first's entry.
    await write(state, SPACE, proposal.deltas)

    seen = len(agent.requests)
    await ingestor.ingest(SPACE, message(message_id=EVENT2), skip_gate=False, decision_id=DECISION)
    second = surface_of("ingest.jurisdiction", seen)

    assert second.startswith(first), "the first ask's base is the second ask's prefix"
    base, changes = _changes_of(second)
    assert base == first
    assert "Lunch of 1200 kcal" in changes, "the first event's entry rides in the section"


def test_the_cache_price_ratio_comes_from_the_environment() -> None:
    from ppma.bootstrap.wiring import CACHE_PRICE_RATIO_ENV, cache_price_ratio
    from ppma.core.surface.layout import PRICE_RATIO

    assert cache_price_ratio({}) == PRICE_RATIO == 10.0
    assert cache_price_ratio({CACHE_PRICE_RATIO_ENV: " 50 "}) == 50.0
    for bad in ("", "cheap", "0.5", "-3", "nan", "inf"):
        assert cache_price_ratio({CACHE_PRICE_RATIO_ENV: bad}) == PRICE_RATIO


def test_each_task_keeps_its_own_base_so_two_views_never_alternate_in_one_log() -> None:
    # #1056 F1: the Commander's open work carries plans and the Ingestor's does not, so the same
    # entry renders two lines. Keyed by task, neither view ever churns the other's log; a task's
    # instructions precede its surface, so tasks never shared a cached prefix anyway.

    layouts = SurfaceLayouts()
    entries = _entries()
    plan = OpenWorkItem(kind="plan", id="p1", title="Run", status="active", since=_at(0))
    with_plan = {"e02": [plan]}
    sides = _sides(entries)[0]
    ingest = layouts.render("s1", SURFACE_EXTERNAL, sides, {}, _at(0), task=J)
    command = layouts.render(
        "s1", SURFACE_EXTERNAL, sides, with_plan, _at(0), task="command.decide"
    )
    for minute in (1, 2, 3):
        assert layouts.render("s1", SURFACE_EXTERNAL, sides, {}, _at(minute), task=J) == ingest
        again = layouts.render(
            "s1", SURFACE_EXTERNAL, sides, with_plan, _at(minute), task="command.decide"
        )
        assert again == command
    assert SEPARATOR not in ingest + command


def test_resistance_measures_the_plain_surface_not_the_laid_out_blocks() -> None:
    # #1056 F2: a full-surface ask may carry the base plus its changes log; the size jurisdiction
    # is told about, and that the proposal records, is the surface's own, as the trim trigger's.
    from ppma.core.ingestor.surfaces import Surfaces, Thresholds

    entries = _entries()
    surfaces = Surfaces(
        entries, {}, Thresholds({}, 0.5), 64_000, space="s1", layouts=SurfaceLayouts()
    )
    surfaces.blocks(_at(0), task=J)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    external, _ = surfaces.blocks(_at(1), task=J)
    assert SEPARATOR in external.content
    surfaces.resistance()
    assert surfaces.asked is not None
    assert surfaces.asked[0] == surfaces.size()


def test_the_system_helpers_read_ids_as_the_prompt_says() -> None:
    # #1056 F3: a changed id is listed once, at its later line.
    from types import SimpleNamespace

    from ppma.hyper_agent.ports.ask import ContextBlock
    from tests.api.system_helpers import external_ids

    entries = _entries(("e1", "e2", "e3"))
    layout = StableSurface()
    _render(layout, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e1", 0.95)
    set_confidence(entries, core_actor(when=_at(1)), "e3", 0.93)
    content = _render(layout, entries, minute=1)
    assert SEPARATOR in content
    request = SimpleNamespace(context=[ContextBlock(label=SURFACE_EXTERNAL, content=content)])
    assert external_ids(request) == ["e1", "e2", "e3"]  # type: ignore[arg-type]  # duck-typed


def test_an_entry_first_shown_in_the_log_that_leaves_gets_a_marker_too() -> None:
    # #1056 F6: departures are checked over everything shown, the log included (#1387).
    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    add(entries, core_actor(when=_at(1)), entry_id="e99", text=f"e99: {LONG}", confidence=0.9)
    second = _render(layout, entries, minute=1)
    assert SEPARATOR in second
    assert '"e99"' in second

    retire(entries, core_actor(when=_at(2)), "e99", "settled")
    third = _render(layout, entries, minute=2)

    assert third.startswith(second.removesuffix("\n]"))  # the log only grew at its end
    assert third.endswith(f"{removal_marker('e99')}\n]")
    assert "e99" in layout.held()


def test_open_work_that_settled_rebases_so_its_answer_is_never_resent() -> None:
    # #1056 F7: a settled record's answer no longer counts in the ask's labels, so a line that
    # showed it may not stay in the base or the log.

    entries = _entries()
    sides = _sides(entries)[0]
    answered = OpenWorkItem(
        kind="command",
        id="c1",
        title="Book",
        status="answered",
        answer={"secret": "the clinic's reply"},
        since=_at(0),
    )
    layout = StableSurface()
    first = layout.render(sides, {"e02": [answered]}, _at(0))
    assert "the clinic's reply" in first
    # An unrelated change only appends, and the answer is still on the surface.
    set_confidence(entries, core_actor(when=_at(1)), "e05", 0.95)
    assert SEPARATOR in layout.render(_sides(entries)[0], {"e02": [answered]}, _at(1))

    settled = layout.render(_sides(entries)[0], {}, _at(2))

    assert settled == render_surface(_sides(entries)[0], {})
    assert "the clinic's reply" not in settled


def test_answerless_open_work_settling_keeps_the_base() -> None:
    # #1056 F8: only an answer carries another app's information; a plan or an unanswered
    # command ending changes no label, so the line's change appends like any other.

    entries = _entries()
    sides = _sides(entries)[0]
    plan = OpenWorkItem(kind="plan", id="p1", title="Run", status="active", since=_at(0))
    layout = StableSurface()
    first = layout.render(sides, {"e02": [plan]}, _at(0))

    ended = layout.render(sides, {}, _at(1))

    base, changes = _changes_of(ended)
    assert base == first
    assert entry_line(entries["e02"]) in changes


def test_pointer_only_open_work_settling_keeps_the_base() -> None:
    entries = _entries()
    sides = _sides(entries)[0]
    answered = OpenWorkItem(
        kind="command",
        id="c1",
        title="Book",
        status="answered",
        answer={"secret": "hidden"},
        since=_at(0),
    )
    layout = StableSurface()
    first = layout.render(sides, {"e02": [answered]}, _at(0), work_answers=False)
    assert "hidden" not in first

    ended = layout.render(sides, {}, _at(1), work_answers=False)

    base, changes = _changes_of(ended)
    assert layout.last_reason == APPENDED
    assert base == first
    assert entry_line(entries["e02"], work_answers=False) in changes


def test_switching_work_answer_mode_rebases_instead_of_mixing_lines() -> None:
    entries = _entries()
    sides = _sides(entries)[0]
    answered = OpenWorkItem(
        kind="command",
        id="c1",
        title="Book",
        status="answered",
        answer={"secret": "shown"},
        since=_at(0),
    )
    layout = StableSurface()
    layout.render(sides, {"e02": [answered]}, _at(0))

    pointers = layout.render(sides, {"e02": [answered]}, _at(1), work_answers=False)

    assert pointers == render_surface(sides, {"e02": [answered]}, work_answers=False)
    assert "shown" not in pointers
    answers = layout.render(sides, {"e02": [answered]}, _at(2))
    assert answers == render_surface(sides, {"e02": [answered]})
    assert "shown" in answers


def test_the_registry_drops_idle_layouts_and_keeps_a_cap() -> None:
    # #1056 F10: an idle layout would rebase anyway, so dropping it costs nothing; a cap bounds
    # the rest, least recently rendered first.
    layouts = SurfaceLayouts(max_layouts=2)
    sides = _sides(_entries())[0]
    for space in ("s1", "s2", "s3"):
        layouts.render(space, SURFACE_EXTERNAL, sides, {}, _at(0), task=J)
    assert len(layouts) == 2
    layouts.render("s9", SURFACE_EXTERNAL, sides, {}, _at(0) + IDLE_REBASE * 2, task=J)
    assert len(layouts) == 1


def test_every_render_names_what_it_did() -> None:
    # #1380: the log attributes each cache reset to its rebase reason.

    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    assert (layout.last_reason, layout.last_appended) == (FIRST, 0)
    _render(layout, entries, minute=1)
    assert (layout.last_reason, layout.last_appended) == (APPENDED, 0)
    set_confidence(entries, core_actor(when=_at(2)), "e02", 0.95)
    _render(layout, entries, minute=2)
    assert (layout.last_reason, layout.last_appended) == (APPENDED, 1)
    retire(entries, core_actor(when=_at(3)), "e03", "settled")
    _render(layout, entries, minute=3)
    assert (layout.last_reason, layout.last_appended) == (APPENDED, 1)  # the removal marker
    layout.render(_sides(entries)[0], {}, _at(3) + IDLE_REBASE + timedelta(minutes=1))
    assert layout.last_reason == IDLE

    answered = OpenWorkItem(
        kind="command", id="c1", title="Book", status="answered", answer={"a": 1}, since=_at(0)
    )
    settling = StableSurface()
    settling.render(_sides(entries)[0], {"e02": [answered]}, _at(0))
    settling.render(_sides(entries)[0], {}, _at(1))
    assert settling.last_reason == SETTLED

    small = _entries(("e1", "e2"))
    long_log = StableSurface()
    long_log.render(_sides(small)[0], {}, _at(0))
    small["e1"] = small["e1"].model_copy(
        update={"claim": small["e1"].claim.model_copy(update={"text": "noise " * 400})}
    )
    long_log.render(_sides(small)[0], {}, _at(1))
    assert long_log.last_reason == LONG_LOG

    costly = StableSurface(price_ratio=2.0)
    _render(costly, entries, minute=0)
    set_confidence(entries, core_actor(when=_at(1)), "e05", 0.9)
    reasons = [(_render(costly, entries, minute=m), costly.last_reason)[1] for m in range(1, 60)]
    assert COSTLY in reasons
    assert reasons[: reasons.index(COSTLY)] == [APPENDED] * reasons.index(COSTLY)


def test_the_registry_tells_its_observer_and_an_evicted_layout_reports_idle() -> None:
    seen: list[LayoutRender] = []
    layouts = SurfaceLayouts(observer=seen.append)
    entries = _entries()
    sides = _sides(entries)[0]
    layouts.render("s1", SURFACE_EXTERNAL, sides, {}, _at(0), task=J)
    set_confidence(entries, core_actor(when=_at(1)), "e02", 0.95)
    layouts.render("s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(1), task=J)
    # Idle past ``idle_rebase``: the registry drops the layout; its next render says why.
    layouts.render("s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(1) + IDLE_REBASE * 2, task=J)

    assert [(r.label, r.task, r.reason, r.appended, r.log_lines) for r in seen] == [
        (SURFACE_EXTERNAL, J, FIRST, 0, 0),
        (SURFACE_EXTERNAL, J, APPENDED, 1, 1),
        (SURFACE_EXTERNAL, J, IDLE, 0, 0),
    ]
    assert all(r.base_tokens > 0 for r in seen)


def test_a_departed_line_that_showed_an_answer_still_rebases() -> None:
    # #1387: an answered command's labels are counted as open work, which settles when the entry
    # leaves, so a line that showed the answer cannot stay in the base (#1056 F7).

    entries = _entries()
    answered = OpenWorkItem(
        kind="command", id="c1", title="Book", status="answered", answer={"a": 1}, since=_at(0)
    )
    layout = StableSurface()
    layout.render(_sides(entries)[0], {"e02": [answered]}, _at(0))
    retire(entries, core_actor(when=_at(1)), "e02", "settled")

    after = layout.render(_sides(entries)[0], {}, _at(1))

    assert after == render_surface(_sides(entries)[0], {})
    assert layout.last_reason == LEFT
    assert "e02" not in layout.held()


def test_an_entry_back_after_its_marker_appends_its_line_again() -> None:
    entries = _entries()
    layout = StableSurface()
    _render(layout, entries, minute=0)
    kept = entries["e04"]
    retire(entries, core_actor(when=_at(1)), "e04", "settled")
    _render(layout, entries, minute=1)
    entries["e04"] = kept  # back on the surface (say, above the threshold again)

    back = _render(layout, entries, minute=2)

    _, changes = _changes_of(back)
    assert changes.index(removal_marker("e04")) < changes.index(entry_line(kept))
    assert layout.dead == {}


def test_dead_lines_past_the_flush_share_rebase() -> None:
    # #1387: departed lines are read on every ask; past FLUSH_SHARE of the base they go at once.
    entries = _entries()
    layout = StableSurface(price_ratio=1000.0)
    first = _render(layout, entries, minute=0)
    reasons = []
    for minute, entry_id in enumerate(IDS[:8], start=1):
        retire(entries, core_actor(when=_at(minute)), entry_id, "settled")
        _render(layout, entries, minute=minute)
        reasons.append(layout.last_reason)

    assert FLUSH in reasons
    flushed = reasons.index(FLUSH)
    assert reasons[:flushed] == [APPENDED] * flushed
    assert flushed >= 3, "a few departures stay as markers before the flush"
    assert first not in _render(layout, entries, minute=20)


def test_the_registry_says_what_a_layout_holds_without_creating_one() -> None:
    layouts = SurfaceLayouts()
    entries = _entries()
    assert layouts.held("s1", SURFACE_EXTERNAL, J) == frozenset()
    assert len(layouts) == 0
    layouts.render("s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(0), task=J)
    retire(entries, core_actor(when=_at(1)), "e05", "settled")
    layouts.render("s1", SURFACE_EXTERNAL, _sides(entries)[0], {}, _at(1), task=J)
    assert layouts.held("s1", SURFACE_EXTERNAL, J) == frozenset(IDS)


def test_evicted_markers_past_the_cap_drop_the_oldest_only() -> None:
    # #1382 F4: the markers were cleared wholesale at the cap, so recent idle layouts said FIRST.
    seen: list[LayoutRender] = []
    layouts = SurfaceLayouts(max_layouts=2, observer=seen.append)
    sides = _sides(_entries())[0]
    # s1 and s2 go idle and are evicted (two markers, the cap); then s3 is evicted too.
    for space in ("s1", "s2"):
        layouts.render(space, SURFACE_EXTERNAL, sides, {}, _at(0), task=J)
    layouts.render("s3", SURFACE_EXTERNAL, sides, {}, _at(0) + IDLE_REBASE * 3, task=J)
    later = _at(0) + IDLE_REBASE * 9
    layouts.render("s9", SURFACE_EXTERNAL, sides, {}, later, task=J)
    seen.clear()
    for space in ("s2", "s3", "s1"):
        layouts.render(space, SURFACE_EXTERNAL, sides, {}, later, task=J)
    # The newest two markers survive; only the oldest (s1) was dropped.
    assert [render.reason for render in seen] == [IDLE, IDLE, FIRST]


def test_a_departed_line_only_in_the_log_is_not_counted_twice() -> None:
    # #1393 F1: the section already carries a log-resident line, so ``dead`` leaves it out and
    # ``carried`` grows by what the ask re-sends, once.
    entries = _entries()
    layout = StableSurface(price_ratio=1000.0)
    _render(layout, entries, minute=0)
    add(entries, core_actor(when=_at(1)), entry_id="e99", text=f"e99: {LONG}", confidence=0.9)
    _render(layout, entries, minute=1)
    before = layout.carried

    retire(entries, core_actor(when=_at(2)), "e99", "settled")
    third = _render(layout, entries, minute=2)

    assert layout.last_reason == APPENDED
    assert "e99" not in layout.dead
    _, changes = _changes_of(third)
    assert layout.carried - before == estimate_tokens(f"\n{SEPARATOR}\n{changes}")


def test_a_departed_base_entry_changed_in_the_log_counts_its_base_line_as_dead() -> None:
    # #1393 F1: the base line is what lies dead in the base; its log line is in the section.
    entries = _entries()
    layout = StableSurface(price_ratio=1000.0)
    _render(layout, entries, minute=0)
    base_line = layout.base_lines["e05"]
    plan = OpenWorkItem(
        kind="plan", id="p1", title="A long plan of morning runs", status="active", since=_at(0)
    )
    layout.render(_sides(entries)[0], {"e05": (plan,)}, _at(1))
    assert estimate_tokens(layout.shown["e05"]) > estimate_tokens(base_line)

    retire(entries, core_actor(when=_at(2)), "e05", "settled")
    _render(layout, entries, minute=2)

    assert layout.last_reason == APPENDED
    assert layout.dead == {"e05": estimate_tokens(base_line)}
