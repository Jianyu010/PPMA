"""The decide ask's surface slice (#1244): the wake's part of the surface, under a budget.

``command.decide`` used to read the whole external surface on every wake — ~244k tokens on the
owner's install, half of all uncached input, and above the model's 272k long-context window. It
now reads the part of the surface the wake is about, under ``DECIDE_SLICE_TOKENS``. What the
wake names, what that links to, the work PPMA has open, the entries that hold work and the
durable profile tier are packed first (the profile within half the part), whatever words are
shared; a surface within the budget is still read whole, through the stable layout when the Core
has one, so nothing changes until the surface outgrows it.
"""

from collections.abc import Mapping, Sequence

import pytest

from ppma.core.commander import call, decide_slice, prompts
from ppma.core.commander.commander import Commander
from ppma.core.commander.decide_slice import DECIDE_SLICE_TOKENS, NEAR_UNTIL
from ppma.core.commander.wakes import WokeBy
from ppma.core.expiry import ExpiryPolicy
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import Entry, EventSource, Handle, Hold, Link, LinkKind, Tier
from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
from ppma.core.surface.render import OpenWorkItem, estimate_tokens, render_surface
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.memory import InMemoryStateStore
from tests.core.commander.helpers import (
    HEALTH,
    NOW,
    SPACE,
    at,
    clock,
    decide,
    entry,
    entry_delta,
    health_manifest,
    ids,
    seed,
    seed_system,
    shell_manifest,
    woke,
)

pytestmark = pytest.mark.anyio

_GENERAL_SOURCE = EventSource(app="diet", type="diet.meal_logged", owner_label="general")
_HEALTH_SOURCE = EventSource(app="health", type="health.reading", owner_label="health")
"""An owner pin resolves to its one label without a manifest (``Labeller.labels``)."""


def _body(words: int = 300) -> str:
    """Enough unrelated words to make one entry cost a slice's worth of dozens."""
    return " ".join(f"errand{index}" for index in range(words))


def _plain(item: Entry) -> Entry:
    """``item`` without an expiry: an entry near its ``until`` is scored like a named one."""
    return item.model_copy(update={"until": None})


def _fillers(count: int, words: int = 300) -> list[Entry]:
    """Unrelated entries, each long enough that a few dozen outgrow the budget."""
    body = _body(words)
    return [
        _plain(entry(f"f{index:04d}", f"Unrelated note {index} {body}")) for index in range(count)
    ]


def _long(entry_id: str, text: str = "", *, words: int = 3000) -> Entry:
    """An entry as costly as a filler, so ranking last keeps it out of a full slice: no rule of
    its own, no room for it either."""
    return _plain(entry(entry_id, f"{text} {_body(words)}".strip()))


def _general(item: Entry) -> Entry:
    """``item`` shaped by an app event declared ``general``: carried by any engine."""
    return item.model_copy(update={"shaped_by": (_GENERAL_SOURCE,), "source_app": "diet"})


def _profile(entry_id: str, words: int = 3000) -> Entry:
    return _plain(entry(entry_id, f"Lasting preference {entry_id} {_body(words)}")).model_copy(
        update={"tier": Tier.PROFILE}
    )


def _work(entry_id: str) -> OpenWorkItem:
    return OpenWorkItem(
        kind="command", id=f"c-{entry_id}", title="ECG", status="open", since=at(-2)
    )


def _view(
    entries: Sequence[Entry],
    *,
    open_work: Mapping[str, Sequence[OpenWorkItem]] | None = None,
) -> call.SpaceView:
    """A space holding just ``entries`` on its external surface."""
    return call.SpaceView(
        space="space",
        entries={item.entry_id: item for item in entries},
        external=tuple(entries),
        open_work={entry_id: list(items) for entry_id, items in (open_work or {}).items()},
        work={},
        plans={},
        manifests={},
        usage={},
        guide="",
        plugin_refs=(),
    )


def _wake(*refs: str, text: str = "") -> WokeBy:
    return WokeBy(kinds=("surface_change",), refs=tuple(refs), text=text)


def _part(
    view: call.SpaceView, wake: WokeBy, layouts: SurfaceLayouts | None = None
) -> call.SurfacePart | None:
    return call.surface_part(view, wake, now=NOW, layouts=layouts)


def _shown(part: call.SurfacePart | None) -> str:
    assert part is not None
    return "".join(block.content for block in part.blocks)


def _chosen(view: call.SpaceView, wake: WokeBy) -> set[str]:
    """The entry ids the decide surface carries for ``wake``."""
    shown = _shown(_part(view, wake))
    return {item.entry_id for item in view.external if f'"id": "{item.entry_id}"' in shown}


def test_a_surface_past_the_budget_carries_a_part_under_it() -> None:
    view = _view([_plain(entry("named", "A named change")), *_fillers(80)])

    part = _part(view, _wake("named"))

    assert part is not None
    assert part.sliced is True, "a sliced ask is told it sees a part (#1244)"
    shown = _shown(part)
    assert estimate_tokens(shown) <= DECIDE_SLICE_TOKENS
    assert '"id": "named"' in shown, "the entry the wake names is in the part"
    assert '"id": "f0079"' not in shown, "the surface's last entry is not"


def test_a_surface_within_the_budget_is_read_whole() -> None:
    view = _view([_plain(entry("one", "A note")), _plain(entry("two", "Another note"))])

    part = _part(view, _wake("one"))

    assert part is not None
    assert part.sliced is False
    assert _chosen(view, _wake("one")) == {"one", "two"}


def test_a_whole_surface_with_a_stable_layout_is_not_a_part() -> None:
    entries = [_plain(entry("one", "A note")), _plain(entry("two", "Another note"))]

    part = _part(_view(entries), _wake("one"), layouts=SurfaceLayouts())

    assert part is None, "a stable layout is not a rendering of a subset of entries"


def test_a_sliced_surface_is_never_rendered_through_the_stable_layout() -> None:
    # A part that changes with every wake has no base the next ask could share: the slice, not
    # the cache, is what keeps decide out of the long-context tier (#1244).
    view = _view([_plain(entry("named", "A named change")), *_fillers(80)])

    part = _part(view, _wake("named"), layouts=SurfaceLayouts())

    assert part is not None
    assert part.sliced is True
    chosen = _chosen(view, _wake("named"))
    assert _shown(part) == render_surface(
        [view.entries[item] for item in chosen], view.open_work, answers=False
    )


def test_a_works_answer_rides_the_ask_once_and_not_per_entry() -> None:
    # #2296: OPEN_WORK carries each open record once, with its answer; the surface's per-entry
    # open work is a pointer. A record about several entries must not repeat its answer on each
    # of them, or a few long answers can push a modest surface past the slice budget for good.
    item = OpenWorkItem(
        kind="dispatch",
        id="d1",
        title="look",
        status="answered",
        # One answer bigger than the whole slice, repeated on each of three entries: the surface
        # would be sliced for nothing if the pointer lines carried it (#2296).
        answer={"reply": "ANSWER-MUST-APPEAR-ONCE" + "x" * (4 * DECIDE_SLICE_TOKENS)},
        since=at(-1),
    )
    work = {f"e{index}": [item] for index in range(3)}
    view = _view([_plain(entry(f"e{index}", "A note")) for index in range(3)], open_work=work)

    part = _part(view, _wake("e0"))

    assert part is not None
    assert part.sliced is False, "the pointer lines fit the budget; the answers are not in them"
    shown = _shown(part)
    assert "ANSWER-MUST-APPEAR-ONCE" not in shown
    assert shown.count('"id": "d1"') == 3, "each entry still names the work hanging on it"


def test_a_stable_layout_past_the_budget_carries_the_pointer_surface() -> None:
    # #2296 review F1: the stable layout keeps answer-bearing lines, so the pointer surface
    # fitting the budget does not bound what it would send. It is measured on its own text and
    # left out when that is past the budget, so one fanned-out answer cannot ride it whole.
    item = OpenWorkItem(
        kind="dispatch",
        id="d1",
        title="look",
        status="answered",
        answer={"reply": "ANSWER-MUST-APPEAR-ONCE" + "x" * (4 * DECIDE_SLICE_TOKENS)},
        since=at(-1),
    )
    work = {f"e{index}": [item] for index in range(3)}
    view = _view([_plain(entry(f"e{index}", "A note")) for index in range(3)], open_work=work)

    assert _part(view, _wake("e0"), layouts=SurfaceLayouts()) is None, "the pointer fits"
    blocks = call.decide_blocks(view, _wake("e0"), now=NOW, layouts=SurfaceLayouts())

    surface = next(block for block in blocks if block.label == SURFACE_EXTERNAL)
    assert "ANSWER-MUST-APPEAR-ONCE" not in surface.content
    assert estimate_tokens(surface.content) <= DECIDE_SLICE_TOKENS


def test_a_stable_layout_within_the_budget_keeps_its_answer_bearing_line() -> None:
    # The fallback above is only for a surface that does not fit: a small answer still rides the
    # stable line, whose rebase rule and departed labels are built on it (#677).
    item = OpenWorkItem(
        kind="dispatch",
        id="d1",
        title="look",
        status="answered",
        answer={"reply": "ANSWER-IN-THE-LINE"},
        since=at(-1),
    )
    work = {f"e{index}": [item] for index in range(3)}
    view = _view([_plain(entry(f"e{index}", "A note")) for index in range(3)], open_work=work)

    blocks = call.decide_blocks(view, _wake("e0"), now=NOW, layouts=SurfaceLayouts())

    surface = next(block for block in blocks if block.label == SURFACE_EXTERNAL)
    assert surface.content.count("ANSWER-IN-THE-LINE") == 3, "the layout's own line, as #677 has it"


def test_a_slice_taken_without_a_measured_size_measures_the_pointer_lines() -> None:
    # #2296 review F3: with no size handed in, the slice's own fallback must measure the lines
    # it carries — otherwise a small pointer surface looks over the budget, is marked sliced,
    # and the ask is told it sees a part it does not.
    item = OpenWorkItem(
        kind="dispatch",
        id="d1",
        title="look",
        status="answered",
        answer={"reply": "ANSWER-MUST-APPEAR-ONCE" + "x" * (4 * DECIDE_SLICE_TOKENS)},
        since=at(-1),
    )
    work = {f"e{index}": [item] for index in range(3)}
    view = _view([_plain(entry(f"e{index}", "A note")) for index in range(3)], open_work=work)

    part = decide_slice.part(
        view.external, view.open_work, view.labeller, _wake("e0"), event_apps=(), now=NOW
    )

    assert part.sliced is False
    shown = "".join(block.content for block in part.blocks)
    assert "ANSWER-MUST-APPEAR-ONCE" not in shown
    assert estimate_tokens(shown) <= DECIDE_SLICE_TOKENS


def test_the_entry_the_wake_links_to_is_in_the_part() -> None:
    # One hop: a waking entry's links are the item it is about, and acting on it with the entry
    # it is bound to out of view is what a decision must not do.
    target = _long("zz-target", "The item PPMA holds")
    source = _plain(entry("named", "A named change")).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="zz-target"),)}
    )
    view = _view([source, target, *_fillers(20, words=3000)])

    assert "zz-target" in _chosen(view, _wake("named"))


def test_the_entry_holding_open_work_is_in_the_part() -> None:
    # No word of the wake reaches it and it ranks last: only the open work brings it in.
    commanded = _long("zz-commanded", "A command is out on this")
    view = _view(
        [commanded, *_fillers(20, words=3000)],
        open_work={"zz-commanded": (_work("zz-commanded"),)},
    )

    assert "zz-commanded" in _chosen(view, _wake())


def test_the_entry_that_holds_work_is_in_the_part() -> None:
    # ADR-0039: decide applies the holder rules, so it must see the entry that holds the work.
    held = _long("zz-held", "Someone else's work").model_copy(
        update={"hold": Hold(work="dispatch-1", holder="other", event_id="e1", held_since=at(-2))}
    )
    view = _view([held, *_fillers(20, words=3000)])

    assert "zz-held" in _chosen(view, _wake())


def test_an_entry_expiring_soon_scores_like_the_one_the_wake_names() -> None:
    # A situation's `until` is when it is expected to leave the surface; a wake can still act on
    # it before the exit check asks (§9).
    soon = _long("zz-soon", "Something wrapping up").model_copy(
        update={"until": NOW + NEAR_UNTIL / 2}
    )
    view = _view([soon, *_fillers(20, words=3000)])

    assert "zz-soon" in _chosen(view, _wake())


def test_an_entry_holding_the_item_the_wake_names_is_in_the_part() -> None:
    handles = Handle(app="list", item_id="itm-77", event_id="e1", seen_at=at(-2))
    holder = _long("zz-holder", "One item, one entry").model_copy(update={"handles": (handles,)})
    view = _view([holder, *_fillers(20, words=3000)])

    assert "zz-holder" in _chosen(view, _wake("itm-77"))


def test_the_profile_tier_is_kept_though_the_words_rank_it_last() -> None:
    profiles = [_profile(f"zzp{index:02d}", words=300) for index in range(20)]
    view = _view([*_fillers(20, words=3000), *profiles])

    shown = _chosen(view, _wake())

    assert any(item.entry_id in shown for item in profiles), "the tier is kept ahead of the rest"


def test_a_long_profile_tier_leaves_most_of_the_part_for_the_others() -> None:
    # The share: profiles packed first must not take the whole part, or a wake would read
    # nothing but the durable tier (#1114, review F4).
    profiles = [_profile(f"zzp{index:02d}", words=300) for index in range(20)]
    view = _view([*profiles, *_fillers(20, words=300)])

    shown = _chosen(view, _wake())

    assert any(item.entry_id in shown for item in profiles), "the tier still gets its share"
    assert any(item.entry_id in shown for item in _fillers(20, words=300)), (
        "the rest of the part goes to the entries the wake is about"
    )


def test_the_part_is_deterministic() -> None:
    view = _view([_plain(entry("named", "A named change")), *_fillers(80)])

    assert _shown(_part(view, _wake("named"))) == _shown(_part(view, _wake("named")))


def test_a_retried_part_is_picked_again_under_the_same_budget() -> None:
    view = _view([_plain(entry("named", "A named change")), *_fillers(80)])
    part = _part(view, _wake("named"))
    assert part is not None

    blocks, labels, withheld = part.less(frozenset({"general"}))

    assert blocks
    assert sum(estimate_tokens(block.content) for block in blocks) <= DECIDE_SLICE_TOKENS
    assert labels <= {"general"}
    assert withheld.entries, "the retry records the entries it left out"


def test_the_wake_names_what_decide_cannot_settle_blind() -> None:
    # The entry it names, and one hop along that entry's links: the item it is about.
    named = _plain(entry("named", "A named change")).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="zz-target"),)}
    )
    other = _plain(entry("other", "Another change"))
    target = _plain(entry("zz-target", "The item PPMA holds"))
    far = _plain(entry("zz-far", "Two hops away")).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="zz-target"),)}
    )

    assert decide_slice.named([named, other, target, far], _wake("named")) == frozenset(
        {"named", "zz-target"}
    )


async def _wake_over(
    entries: Sequence[Entry], *, layouts: SurfaceLayouts | None = None
) -> AskRequest:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health."})
    await seed(state, SPACE, [entry_delta(item) for item in entries])
    agent = FakeAgent({"command.decide": decide(review="Nothing to do.")}, clock=clock)
    commander = Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        layouts=layouts,
    )
    await commander.wake(SPACE, woke(refs=("named",)))
    return agent.requests[0]


async def test_a_wake_over_a_large_surface_is_told_it_sees_a_part() -> None:
    request = await _wake_over([_plain(entry("named", "A named change")), *_fillers(80)])

    assert prompts.DECIDE_SLICE_ADDITION in request.instructions
    surface = next(block for block in request.context if block.label == "SURFACE_EXTERNAL")
    assert estimate_tokens(surface.content) <= DECIDE_SLICE_TOKENS
    assert '"id": "named"' in surface.content


async def test_a_wake_over_a_small_surface_is_not_told_it_sees_a_part() -> None:
    request = await _wake_over([_plain(entry("named", "A named change"))], layouts=SurfaceLayouts())

    assert prompts.DECIDE_SLICE_ADDITION not in request.instructions
    assert prompts.DECIDE_FRAMING.strip() in request.instructions
    # The whole surface through the stable layout, as before #1244.
    surface = next(block for block in request.context if block.label == "SURFACE_EXTERNAL")
    assert '"id": "named"' in surface.content


def test_the_budget_stays_under_the_long_context_window() -> None:
    assert DECIDE_SLICE_TOKENS == 6_000
    assert DECIDE_SLICE_TOKENS < 272_000


def test_due_names_the_entries_inside_the_window() -> None:
    soon = entry("zz-soon", "Something wrapping up", until=NOW + NEAR_UNTIL)
    later = entry("zz-later", "Something far off", until=NOW + NEAR_UNTIL * 2)
    past = entry("zz-past", "Something already over", until=NOW - NEAR_UNTIL)

    assert decide_slice.due([soon, later, past], NOW) == frozenset({"zz-soon"})


def test_the_stamp_covers_the_part_and_not_the_surface_it_leaves_out() -> None:
    # A health entry the part does not carry must not be stamped on the ask (#1244 review F1):
    # the engine would refuse a part that never held it.
    named = _general(_plain(entry("named", "A named change")))
    secret = _long("zz-secret").model_copy(update={"shaped_by": (_HEALTH_SOURCE,)})
    view = _view([named, *(_general(item) for item in _fillers(80)), secret])
    wake = _wake("named")
    part = _part(view, wake)

    assert part is not None
    assert part.sliced is True
    assert "zz-secret" not in part.shown
    assert "health" not in call.decide_labels(view, wake, carried=part.shown)
    assert "health" in call.decide_labels(view, wake), "the whole surface still carries it"


def test_a_whole_surface_is_stamped_as_it_was() -> None:
    view = _view([_plain(entry("named", "A named change")), _plain(entry("other", "Another"))])
    wake = _wake("named")
    part = _part(view, wake)

    assert part is not None
    assert part.sliced is False
    assert part.shown == {"named", "other"}
    assert call.decide_labels(view, wake, carried=part.shown) == call.decide_labels(view, wake)


def test_a_moderate_surface_is_bounded_without_losing_the_waking_entry() -> None:
    view = _view([_plain(entry("named", "A named change")), *_fillers(30, words=200)])
    assert 8_000 < estimate_tokens(render_surface(view.external, {})) < 32_000
    selected = _part(view, _wake("named"))
    assert selected is not None
    assert selected.sliced
    assert estimate_tokens(_shown(selected)) <= 8_000
    assert '"id": "named"' in _shown(selected)


def test_the_final_split_keeps_every_must_beside_a_long_profile_tier() -> None:
    # A07: several musts, from three different rules, beside a profile tier long enough to fill
    # the part on its own. The musts are packed outside the profile's share and the final split
    # never trims one, so the tail takes none of the room they need — even though they alone
    # overrun the budget (A06's rule, for several musts at once).
    named = _long("zzm-named", "A named change", words=1000).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="zzm-linked"),)}
    )
    linked = _long("zzm-linked", "The item the change is about", words=1000)
    commanded = _long("zzm-commanded", "A command is out on this", words=1000)
    profiles = [_profile(f"zzp{index:02d}", words=1000) for index in range(20)]
    tail = _fillers(20, words=1000)
    view = _view(
        [named, linked, commanded, *profiles, *tail],
        open_work={"zzm-commanded": (_work("zzm-commanded"),)},
    )
    wake = _wake("zzm-named")
    part = _part(view, wake)

    assert part is not None
    assert part.sliced is True
    chosen = _chosen(view, wake)
    musts = {"zzm-named", "zzm-linked", "zzm-commanded"}
    assert musts <= chosen, "the split drops no must to stay under the budget"
    assert not chosen & {item.entry_id for item in profiles}, (
        "the profile tier takes none of the room the musts need"
    )
    assert estimate_tokens(_shown(part)) > DECIDE_SLICE_TOKENS, (
        "they survive the split, not by fitting: the musts alone overrun the budget"
    )

    without_musts = _view([*profiles, *tail])
    assert any(item.entry_id in _chosen(without_musts, _wake()) for item in profiles), (
        "the same tier is carried when nothing else claims the room"
    )
