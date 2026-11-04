"""The decide ask's menu reading (#1767, handoff §5): a bounded catalogue plus its details.

Stage A replaces "the ask carries the surface" with "the ask carries a menu of it and the full text
of the entries the Core expanded". What decides an entry is in full is the slice's own rule
(``decide_slice.must``), so the two representations cannot disagree about what a decision is wrong
without; a must entry is never dropped or truncated, and the catalogue says in its own header how
much of the surface it shows. The read set counts only what the details block rendered: a menu line
is a pointer with a preview, never evidence of having read the entry (handoff §6.1).
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import cast

import pytest

from ppma.core.commander import call, prompts, reading
from ppma.core.commander.commander import Commander
from ppma.core.commander.reading import DETAILS_TOKENS, MENU_TOKENS, Reading
from ppma.core.commander.wakes import WokeBy
from ppma.core.expiry import ExpiryPolicy
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.retrieval.lookup import lookup_entries, render_digest
from ppma.core.retrieval.types import MENU_FORMAT, OPTIONAL_PREFETCH_TOP_K, entry_version
from ppma.core.surface.entry import Entry, EventSource, Lifecycle, Link, LinkKind, Origin, Times
from ppma.core.surface.layout import (
    SURFACE_DETAILS_EXTERNAL,
    SURFACE_EXTERNAL,
    SURFACE_MENU_EXTERNAL,
    SurfaceLayouts,
)
from ppma.core.surface.menu import PREVIEW_CHARS
from ppma.core.surface.render import OpenWorkItem, estimate_tokens, render_surface
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.core.commander.helpers import (
    HEALTH,
    NOW,
    SPACE,
    at,
    clock,
    command,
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
"""An owner pin resolves to its one label without a manifest (``Labeller.labels``)."""


def _body(words: int = 300) -> str:
    """Enough unrelated words to make one entry cost a details budget's worth of dozens."""
    return " ".join(f"errand{index}" for index in range(words))


def _plain(item: Entry) -> Entry:
    """``item`` without an expiry: an entry near its ``until`` is scored like a named one."""
    return item.model_copy(update={"until": None})


def _long(entry_id: str, text: str = "", *, words: int = 3000) -> Entry:
    """An entry as costly as a filler, so only a rule of its own keeps it in the details."""
    return _plain(entry(entry_id, f"{text} {_body(words)}".strip()))


def _long_fillers(count: int, *, words: int = 3000) -> list[Entry]:
    """Unrelated entries, each long enough that a few dozen outgrow the details budget."""
    return [
        _long(f"f{index:04d}", f"Unrelated note {index}", words=words) for index in range(count)
    ]


def _general(item: Entry) -> Entry:
    """``item`` shaped by an app event declared ``general``: carried by any engine."""
    return item.model_copy(update={"shaped_by": (_GENERAL_SOURCE,), "source_app": "diet"})


def _view(
    entries: Sequence[Entry],
    *,
    internal: Sequence[Entry] = (),
    open_work: Mapping[str, Sequence[OpenWorkItem]] | None = None,
    waking_requests: Sequence[str] = (),
) -> call.SpaceView:
    """A space whose external surface is ``entries``; ``internal`` is held but not on it.

    ``waking_requests`` are ``user.request`` events on record that no entry holds (#1695): an event
    can be in the record while ingest has committed nothing that renders it.
    """
    return call.SpaceView(
        space="space",
        entries={item.entry_id: item for item in (*entries, *internal)},
        external=tuple(entries),
        open_work={entry_id: list(items) for entry_id, items in (open_work or {}).items()},
        work={},
        plans={},
        manifests={},
        usage={},
        guide="",
        plugin_refs=(),
        waking_requests=tuple(waking_requests),
    )


def _wake(*refs: str, text: str = "") -> WokeBy:
    return WokeBy(kinds=("surface_change",), refs=tuple(refs), text=text)


def _read(view: call.SpaceView, wake: WokeBy) -> Reading:
    return reading.reading(view, wake, now=NOW)


def _block(part: Reading, label: str) -> str:
    """The content of the block labelled ``label``, as the ask carries it."""
    return next(block.content for block in part.blocks if block.label == label)


def _menu(part: Reading) -> dict[str, object]:
    """The menu block's header and lines, parsed."""
    return cast(dict[str, object], json.loads(_block(part, SURFACE_MENU_EXTERNAL)))


def _details(part: Reading) -> list[dict[str, object]]:
    """The entries the details block renders, in its own (creation) order."""
    return cast(list[dict[str, object]], json.loads(_block(part, SURFACE_DETAILS_EXTERNAL)))


def _lines(part: Reading) -> list[str]:
    """The ids the menu lists, in order."""
    entries = _menu(part)["entries"]
    assert isinstance(entries, list)
    return [str(item["id"]) for item in entries]


def test_a_small_surface_is_a_menu_beside_the_entries_it_expands() -> None:
    # A01: even a surface that would fit whole is read as a catalogue, so the shape of the ask does
    # not depend on how large the space happens to be.
    view = _view([_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))])

    part = _read(view, _wake("named"))

    assert _lines(part) == ["named", "other"], "every visible entry has a line"
    assert [item["id"] for item in _details(part)] == ["named"], "only the wake's entry is in full"
    assert part.coverage.menu_versions.keys() == {"named", "other"}
    assert part.coverage.full_versions.keys() == {"named"}


def test_one_entry_carries_one_version_across_both_blocks() -> None:
    # A20: the menu's line and the details' full text are one read of one entry, so the read set
    # cannot say it saw two versions of it. Coverage is read off the entries each block renders, not
    # off a mapping handed in beside them, so "menu at v7, details at v8" has no way to be built.
    item = _plain(entry("named", "A named change"))
    view = _view([item, _plain(entry("other", "Elsewhere"))])

    part = _read(view, _wake("named"))

    assert part.coverage.menu_versions["named"] == part.coverage.full_versions["named"]
    assert part.coverage.full_versions["named"] == entry_version(item)


def test_a_moved_entry_no_longer_covers_what_the_decision_read() -> None:
    # A20's other half: a mixed read is detectable only because a read set names the version it
    # carried. Once the entry moves, the older reading covers nothing of the newer one - which is
    # what lets a decision on the old text be refused instead of published (A21 is the rerun).
    item = _plain(entry("named", "A named change"))
    first = _read(_view([item, _plain(entry("other", "Elsewhere"))]), _wake("named"))

    moved = item.model_copy(
        update={
            "claim": item.claim.model_copy(update={"text": "A named change, corrected"}),
            "times": item.times.model_copy(
                update={"last_changed": item.times.last_changed + timedelta(seconds=1)}
            ),
        }
    )
    second = _read(_view([moved, _plain(entry("other", "Elsewhere"))]), _wake("named"))

    old, new = first.coverage.full_versions["named"], second.coverage.full_versions["named"]
    assert new > old, "the corrected text has a version of its own"
    assert first.coverage.covers("named", new) is False, "an old reading cannot claim newer text"
    assert second.coverage.covers("named", new) is True


def test_the_header_says_when_the_menu_is_incomplete_with_the_true_total() -> None:
    # A08: a bounded window must never be read as "the space holds nothing else" (§5.3).
    entries = [_plain(entry(f"e{index:03d}", "x" * 120)) for index in range(80)]
    view = _view(entries, internal=[_plain(entry("hidden", "Not on the external surface"))])

    part = _read(view, _wake("e000"))

    header = _menu(part)["menu"]
    assert isinstance(header, dict)
    assert header["visible_total"] == 80, "an internal entry is not part of the surface"
    assert 0 < header["menu_shown"] < header["visible_total"]
    assert header["menu_incomplete"] is True
    assert len(_lines(part)) == header["menu_shown"]
    assert estimate_tokens(_block(part, SURFACE_MENU_EXTERNAL)) <= MENU_TOKENS


def test_a_target_beyond_the_menu_window_is_still_reached_by_its_words() -> None:
    # ID11: the window the menu shows is a render bound, not the range a search may read. A large
    # space lists a prefix of itself; an entry in the unshown part must still be found from the
    # whole authorised set, or "not on the menu" would quietly become "not in the space" - the same
    # confusion A08 stops a reader from making, and this stops the Core from making it. The fillers
    # are long as well as many, so the details budget also runs out before it reaches the target:
    # an entry that got expanded would be listed first and the test would prove nothing about
    # search reaching past the window.
    fillers = [_long(f"e{index:03d}", "x" * 120, words=3000) for index in range(80)]
    target = _long("zz_allotment", "Allotment shed needs a new water butt before winter", words=0)
    view = _view([*fillers, target])

    quiet = _read(view, _wake())

    header = _menu(quiet)["menu"]
    assert isinstance(header, dict)
    assert header["menu_incomplete"] is True, "the fixture has to truncate or it proves nothing"
    assert "zz_allotment" not in _lines(quiet), "the target really is in the unshown part"
    assert "zz_allotment" not in [str(item["id"]) for item in _details(quiet)]
    assert quiet.coverage.read_in_full("zz_allotment") is False

    asked = _read(view, _wake(text="water butt"))

    assert "zz_allotment" in _lines(asked), "a hit is listed even when the window truncates"
    assert "zz_allotment" in [str(item["id"]) for item in _details(asked)]
    assert asked.coverage.read_in_full("zz_allotment"), "found by its words, then read in full"
    other = _menu(asked)["menu"]
    assert isinstance(other, dict)
    assert other["visible_total"] == header["visible_total"], "one view, one authorised range"
    assert other["format"] == header["format"]


def test_the_header_and_the_details_block_agree() -> None:
    # A08: ``details_shown`` is a count a reader can check against the block beside it.
    view = _view([_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))])

    part = _read(view, _wake("named"))

    header = _menu(part)["menu"]
    assert isinstance(header, dict)
    assert header["details_shown"] == len(_details(part)) == 1
    assert header["menu_incomplete"] is False


def test_a_must_entry_is_expanded_even_past_the_details_budget() -> None:
    # A06: the wake's own entry is never dropped or truncated, however large it is (§5.2).
    view = _view([_long("named", "The entry the wake names", words=4000)])

    part = _read(view, _wake("named"))

    assert [item["id"] for item in _details(part)] == ["named"]
    assert estimate_tokens(_block(part, SURFACE_DETAILS_EXTERNAL)) > DETAILS_TOKENS
    assert part.coverage.read_in_full("named")


def test_a_must_entry_survives_long_entries_that_would_fill_the_details() -> None:
    # A02/A07: no ranking and no other entry's size can push out what the wake is about.
    view = _view([_plain(entry("named", "A named change")), *_long_fillers(40)])

    part = _read(view, _wake("named"))

    assert [item["id"] for item in _details(part)] == ["named"]
    assert estimate_tokens(_block(part, SURFACE_DETAILS_EXTERNAL)) <= DETAILS_TOKENS


def test_an_entry_only_listed_in_the_menu_is_not_read_in_full() -> None:
    # A09: a preview is a hint; a menu line never counts as having read the entry (§6.1).
    view = _view([_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))])

    part = _read(view, _wake("named"))

    assert "other" in _lines(part)
    assert part.coverage.read_in_full("other") is False
    assert part.coverage.full_versions.get("named") is not None


def test_the_details_carry_the_claim_and_never_the_evidence() -> None:
    # A13: the details block is a rendering of entries, never the replicas inside them.
    item = _plain(entry("named", "Resting heart rate 92 bpm"))
    view = _view([item])

    part = _read(view, _wake("named"))

    rendered = _block(part, SURFACE_DETAILS_EXTERNAL)
    assert "Resting heart rate 92 bpm" in rendered
    assert "ev1" not in rendered, "an evidence replica is never on a surface"
    assert "summary" not in rendered
    assert '"evidence":' not in rendered, "only the count reaches the model"
    assert '"evidence_count": 1' in rendered


def test_an_entry_the_view_may_not_read_is_not_allowed_not_missing() -> None:
    # A14: an internal entry's id "exists and you may not read it" — never "no such entry".
    view = _view([_plain(entry("named", "A named change"))], internal=[_plain(entry("inner", "x"))])

    part = _read(view, _wake("named", "inner"))

    assert [item["id"] for item in _details(part)] == ["named"]
    assert "inner" not in _lines(part), "an id the view may not read has no line either"
    bundle = lookup_entries(["inner"], reading.entry_view(view))
    assert bundle.not_allowed == ("inner",)
    assert bundle.missing == ()


def test_a_reduction_drops_the_entry_from_the_full_coverage() -> None:
    # A17: a retry re-renders from the permitted entries, and the read set it leaves behind says
    # the dropped entry was not read — a menu line must not survive a reduction that removed it.
    general = _general(_plain(entry("general-one", "A general note")))
    view = _view([general, _plain(entry("health-one", "A health note"))])
    part = _read(view, _wake("general-one", "health-one"))
    assert part.coverage.full_versions.keys() == {"general-one", "health-one"}

    reduced, withheld = part.reduced(frozenset({"general"}))

    assert withheld.entries == ("health-one",)
    assert withheld.labels == ("financial", "health", "personal")
    assert reduced.labels == frozenset({"general"})
    assert reduced.coverage.full_versions.keys() == {"general-one"}
    assert reduced.coverage.menu_versions.keys() == {"general-one"}
    assert "health-one" not in _block(reduced, SURFACE_MENU_EXTERNAL)
    assert "health-one" not in _block(reduced, SURFACE_DETAILS_EXTERNAL)


def test_a_reduction_recomputes_challenge_digests_for_remaining_details() -> None:
    older = _general(_plain(entry("older", "Dinner is at seven"))).model_copy(
        update={
            "origin": Origin.APP,
            "times": Times(first_seen=at(-2), last_seen=at(-2), last_changed=at(-2), stated=at(-2)),
        }
    )
    newer = _plain(entry("newer", "Dinner is at eight")).model_copy(
        update={
            "origin": Origin.APP,
            "links": (Link(kind=LinkKind.CONTRADICTS, to="older"),),
            "times": Times(first_seen=at(-1), last_seen=at(-1), last_changed=at(-1), stated=at(-1)),
        }
    )
    part = _read(_view([older, newer]), _wake("older", "newer"))
    assert "challenged" in _details(part)[0]

    reduced, _ = part.reduced(frozenset({"general"}))

    (remaining,) = _details(reduced)
    assert remaining["id"] == "older"
    assert "challenged" not in remaining
    canonical = json.dumps(remaining, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    assert reduced.coverage.full_render_digests == {"older": digest}


def test_an_id_matched_by_several_reasons_is_listed_once() -> None:
    # ID08: one entry is one line and one detail, however many reasons reached it.
    target = _plain(entry("target", "A marker item"))
    source = _plain(entry("named", "A named change")).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="target"),)}
    )
    view = _view([source, target])

    part = _read(view, _wake("named", "target", text="marker"))

    assert _lines(part).count("target") == 1
    assert [item["id"] for item in _details(part)].count("target") == 1
    assert part.coverage.full_versions.keys() == {"named", "target"}


def test_reading_is_a_pure_rendering_of_what_it_was_given() -> None:
    # A33/ID13: ``reading`` takes a view and returns text; it holds no agent and no store, so a
    # menu reading can neither spend a model call nor write.
    view = _view([_plain(entry("named", "A named change"))])

    first = _read(view, _wake("named"))
    second = _read(view, _wake("named"))

    assert first.blocks == second.blocks, "two identical readings render identical text"
    assert first.coverage == second.coverage


async def _request(
    entries: Sequence[Entry],
    *,
    menu_reading: bool,
    layouts: SurfaceLayouts | None = None,
) -> AskRequest:
    """One wake's decide request; a given ``layouts`` is the store that ask renders through."""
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
        menu_reading=menu_reading,
    )
    await commander.wake(SPACE, woke(refs=("named",)))
    assert len(agent.requests) == 1, "a menu reading adds no second business ask"
    return agent.requests[0]


async def test_menu_reading_off_carries_the_surface_exactly_as_before() -> None:
    entries = [_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))]

    request = await _request(entries, menu_reading=False)

    labels = [block.label for block in request.context]
    assert SURFACE_EXTERNAL in labels
    assert SURFACE_MENU_EXTERNAL not in labels
    assert SURFACE_DETAILS_EXTERNAL not in labels
    surface = next(block for block in request.context if block.label == SURFACE_EXTERNAL)
    assert surface.content == render_surface(entries, {})
    assert prompts.DECIDE_MENU_ADDITION not in request.instructions


async def test_menu_reading_on_carries_a_menu_and_its_details() -> None:
    entries = [_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))]

    request = await _request(entries, menu_reading=True)

    labels = [block.label for block in request.context]
    assert SURFACE_MENU_EXTERNAL in labels
    assert SURFACE_DETAILS_EXTERNAL in labels
    assert SURFACE_EXTERNAL not in labels
    assert labels.index(SURFACE_DETAILS_EXTERNAL) == labels.index(SURFACE_MENU_EXTERNAL) + 1
    assert prompts.DECIDE_MENU_ADDITION in request.instructions
    assert prompts.DECIDE_SLICE_ADDITION not in request.instructions
    menu = json.loads(
        next(block for block in request.context if block.label == SURFACE_MENU_EXTERNAL).content
    )
    assert menu["menu"]["visible_total"] == 2
    assert menu["menu"]["details_shown"] == 1


def _request_block(request: AskRequest, label: str) -> str:
    """One block of the request the engine was actually given, as it reached it."""
    return next(block.content for block in request.context if block.label == label)


async def test_switching_to_a_menu_reading_and_back_leaves_the_surface_as_it_was() -> None:
    # A18: the representation belongs to the ask, not to the space. A menu wake renders no layout,
    # so the menu cannot become this task's base; switching the format back renders exactly what
    # the last plain wake rendered, as a store that never saw either also does. What makes a cache
    # hit possible is the prefix staying byte-identical, so the same format read twice renders the
    # same text - the menu's own lines as well as the surface a plain wake builds.
    entries = [_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))]
    layouts = SurfaceLayouts()
    assert len(layouts) == 0, "a fresh Core holds no layout yet"

    before = await _request(entries, menu_reading=False, layouts=layouts)
    plain_before = _request_block(before, SURFACE_EXTERNAL)
    assert len(layouts) == 1, "the plain wake is what creates this task's one layout"

    menu = await _request(entries, menu_reading=True, layouts=layouts)
    labels = [block.label for block in menu.context]
    assert SURFACE_MENU_EXTERNAL in labels
    assert SURFACE_DETAILS_EXTERNAL in labels
    assert SURFACE_EXTERNAL not in labels, "the menu replaces the surface for this ask"
    assert len(layouts) == 1, "a menu block is a label, never a layout key of its own"

    menu_text = _request_block(menu, SURFACE_MENU_EXTERNAL)
    details_text = _request_block(menu, SURFACE_DETAILS_EXTERNAL)
    again = await _request(entries, menu_reading=True, layouts=layouts)
    assert _request_block(again, SURFACE_MENU_EXTERNAL) == menu_text
    assert _request_block(again, SURFACE_DETAILS_EXTERNAL) == details_text, (
        "a second menu ask reads the same prefix, so its cache can be hit"
    )

    after = await _request(entries, menu_reading=False, layouts=layouts)
    assert _request_block(after, SURFACE_EXTERNAL) == plain_before, (
        "the menu wake wrote nothing over the base this task shares"
    )
    assert len(layouts) == 1, "rolling back reuses that base instead of starting a second"

    cold = await _request(entries, menu_reading=False, layouts=SurfaceLayouts())
    assert _request_block(cold, SURFACE_EXTERNAL) == plain_before, (
        "the base is a function of the entries, so a menu wake cost it nothing"
    )


async def test_the_request_carries_the_menu_and_exactly_the_ids_it_expanded() -> None:
    # Handoff §13.3.7: what the acceptance turns on is provable from the fake request itself -
    # ``surface = menu`` and ``details_ids`` are the ids that were looked up, not a count in a
    # header. A saving nobody can trace to a selection is not this design.
    entries = [_plain(entry("named", "A named change")), *_long_fillers(6)]

    request = await _request(entries, menu_reading=True)

    labels = [block.label for block in request.context]
    assert SURFACE_EXTERNAL not in labels, "the menu replaces the surface, it does not join it"
    assert SURFACE_MENU_EXTERNAL in labels
    assert SURFACE_DETAILS_EXTERNAL in labels
    parsed = json.loads(_request_block(request, SURFACE_MENU_EXTERNAL))
    assert parsed["menu"]["format"] == MENU_FORMAT, "the block says in its own header what it is"
    assert parsed["menu"]["visible_total"] == len(entries)

    details = json.loads(_request_block(request, SURFACE_DETAILS_EXTERNAL))
    expanded = [item["id"] for item in details]
    assert expanded == ["named"], "exactly the wake's own entry, and nothing to fill a budget"
    listed = [line["id"] for line in parsed["entries"]]
    assert set(expanded) <= set(listed), "nothing is in full that has no line to point at it"
    # A filler's 3000-word body reaches no block: its line is a preview, which is the deal.
    for label in (SURFACE_MENU_EXTERNAL, SURFACE_DETAILS_EXTERNAL):
        assert "errand2990" not in _request_block(request, label)


def test_coverage_is_read_from_the_blocks_that_were_rendered() -> None:
    """A read set is built from rendered text, so its two halves cannot describe a third thing."""
    answered = OpenWorkItem(
        kind="command",
        id="c1",
        title="Book",
        status="answered",
        answer={"detail": "reply"},
        since=at(-1),
    )
    view = _view(
        [_plain(entry("named", "A named change")), _plain(entry("other", "Elsewhere"))],
        open_work={"named": (answered,)},
    )

    part = _read(view, _wake("named"))

    assert part.coverage.space == view.space
    assert part.coverage.format_version == MENU_FORMAT
    assert part.coverage.menu_versions.keys() == {"named", "other"}
    assert part.coverage.full_versions.keys() == {"named"}
    rendered = _details(part)[0]
    rendered_work = cast(list[dict[str, object]], rendered["open_work"])
    assert "answer" not in rendered_work[0]
    canonical = json.dumps(rendered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    assert part.coverage.full_render_digests == {"named": digest}


def test_a_details_digest_is_the_pointer_text_the_ask_carries() -> None:
    # #2296 review F2: the details block leaves the answers to OPEN_WORK, so the digest it
    # records must be of the pointer line it renders, not of the answer-bearing one.
    item = OpenWorkItem(
        kind="dispatch",
        id="d1",
        title="look",
        status="answered",
        answer={"reply": "ANSWER-CARRIED-ONCE"},
        since=at(-1),
    )
    view = _view([_plain(entry("named", "A named change"))], open_work={"named": [item]})

    part = _read(view, _wake("named"))

    entry_view = reading.entry_view(view)
    digest = render_digest(view.entries["named"], entry_view, work_answers=False)
    assert part.coverage.full_render_digests["named"] == digest
    assert render_digest(view.entries["named"], entry_view) != digest, "not the line never sent"


def _diet_manifest() -> AppManifest:
    meal = EventTypeDecl(
        type="diet.meal_logged", description="A meal.", payload_schema={}, sensitivity="general"
    )
    return AppManifest(app="diet", version="1.0.0", display_name="Diet", emits=(meal,))


async def test_a_menu_reading_is_retried_without_what_the_engine_may_not_read() -> None:
    # The reduction path works for a reading exactly as for a surface: the entry the engine lacks
    # clearance for leaves both blocks together, and the decision says it decided with less (#447).
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state, (health_manifest(), shell_manifest(), _diet_manifest()), usage={HEALTH: "Health."}
    )
    await seed(
        state,
        SPACE,
        [
            entry_delta(_general(_plain(entry("g1", "Lunch of 1200 kcal", category="fact")))),
            entry_delta(_plain(entry("s1", "Sleeps badly"))),
        ],
    )
    engine = FakeAgent({"command.decide": decide(review="Nothing to do.")}, clock=clock)
    commander = Commander(
        state,
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        menu_reading=True,
    )

    proposal = await commander.wake(
        SPACE, WokeBy(kinds=("surface_change",), refs=("g1",), text="sleeps")
    )

    assert proposal.skipped is None
    assert len(engine.requests) == 1, "the refused ask was never sent; only the retry was"
    sent = "\n".join(block.content for block in engine.requests[0].context)
    assert "g1" in sent
    assert "s1" not in sent, "the health entry left the menu and the details together"
    assert "Sleeps badly" not in sent
    withheld = [ref for ref in proposal.basis if ref.kind == "withheld"]
    assert withheld
    assert "s1" in withheld[0].ref


def test_a_rule_12_notice_names_its_entry_to_the_search_too() -> None:
    # §5.1: ``decide_slice.named`` reads an ``unplaced:`` ref as the id it names, so the search the
    # menu is built from reads it the same way. A query that dropped those refs would rank a rule 12
    # notice's own entry as if the wake had not named it, and the two representations of one wake
    # would stop agreeing about what the wake is about.
    woke_by = WokeBy(kinds=("unplaced",), refs=("unplaced:named", "plan:p1"))
    query = reading._query(woke_by, ("inbox",))

    assert "named" in query.entry_refs
    assert "named" in query.link_roots
    assert "named" in query.work_refs
    assert "plan:p1" in query.entry_refs, "a ref that names no entry is simply not found"
    assert query.item_refs == (), "a wake carries no (app, item_id) pair"
    assert query.gate_ids == (), "no ref kind carries a gate selection"
    assert query.app == "inbox", "the app only boosts the ranking"


async def test_a_retry_does_not_still_call_the_entry_it_dropped_a_menu_line() -> None:
    """A17: the retry's read set is the retry's own. ``s1`` was a menu line the engine had no
    clearance for, so the retry took it out of the menu and the details together; a decision that
    names it is then judged on the surface the retry carried, not on the one before it, and it is
    not reported as "listed but unread" - after the reduction it was neither."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state, (health_manifest(), shell_manifest(), _diet_manifest()), usage={HEALTH: "Health."}
    )
    await seed(
        state,
        SPACE,
        [
            entry_delta(_general(_plain(entry("g1", "Lunch of 1200 kcal", category="fact")))),
            entry_delta(_plain(entry("s1", "Sleeps badly"))),
        ],
    )
    engine = FakeAgent(
        {"command.decide": decide(review="Recording an ECG.", commands=[command(about=["s1"])])},
        clock=clock,
    )
    commander = Commander(
        state,
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        menu_reading=True,
    )

    # No wake text: ``s1`` matches nothing, so it stays a menu line that the details never expand.
    proposal = await commander.wake(SPACE, WokeBy(kinds=("surface_change",), refs=("g1",)))

    assert len(engine.requests) == 1, "only the retry was sent"
    assert "Sleeps badly" not in "\n".join(block.content for block in engine.requests[0].context), (
        "the retry carried no text of the entry it dropped"
    )
    reasons = [ref.note or "" for ref in proposal.basis if ref.kind == "unmet"]
    assert not [reason for reason in reasons if "was listed in the surface menu" in reason], (
        "the retry dropped s1 from the menu, so it is not a listed-and-unread entry"
    )
    assert [draft.about for draft in proposal.commands] == [("s1",)]


def test_a_negation_past_the_preview_reaches_the_model_with_the_full_entry() -> None:
    # A03: the catalogue shows at most ``PREVIEW_CHARS`` characters of a claim, so a constraint
    # stated after that cannot be inferred from the menu. The entry the wake names must therefore
    # arrive in full, or the model decides from a preview that hides the very words that make the
    # action wrong.
    constraint = "Do not book the Tuesday slot: the studio is closed that week."
    preamble = "Weekly studio booking, raised twice and never settled. " * 2
    item = _plain(entry("named", f"{preamble}{constraint}"))
    assert len(preamble) > PREVIEW_CHARS, "the constraint has to sit past the preview's cut"
    view = _view([item])

    part = _read(view, _wake("named"))

    listed = cast(list[dict[str, object]], _menu(part)["entries"])
    preview = str(listed[0]["preview"])
    assert constraint not in preview, "a preview cannot carry a constraint stated this late"
    assert constraint in _block(part, SURFACE_DETAILS_EXTERNAL), "the full entry carries it"


def test_two_entries_one_name_stay_two_objects_with_their_own_app() -> None:
    # A04: the same name in two apps is two entries, not one fact with two homes. The wake names one
    # by id, so only that one is read in full; the other keeps its own line and its own app, and
    # nothing - neither text nor provenance - carries over from one to the other.
    claim = "Alex owes the deposit for the flat"
    here = _plain(entry("alex_here", claim)).model_copy(update={"source_app": HEALTH})
    there = _plain(entry("alex_there", claim)).model_copy(update={"source_app": "megaentrance"})
    view = _view([here, there])

    part = _read(view, _wake("alex_there"))

    listed = cast(list[dict[str, object]], _menu(part)["entries"])
    assert [item["id"] for item in listed] == ["alex_here", "alex_there"]
    assert [item["app"] for item in listed] == [[HEALTH], ["megaentrance"]], (
        "each keeps its own app"
    )
    assert [item["id"] for item in _details(part)] == ["alex_there"]
    assert part.coverage.read_in_full("alex_here") is False, "a namesake is not a read"


def test_two_entries_alike_in_category_app_and_preview_stay_two_records() -> None:
    # ID01: identity is the ID, not the content. Two entries that agree in category, app and the
    # preview the menu shows are still two records - the menu carries both lines, and a wake naming
    # both reads both back. Collapsing them (by digest, by rendered text, by "the same claim")
    # would drop one of the two things the space holds without anything saying so, and A04 above
    # cannot see it because there the two entries differ in the app, which keeps them apart.
    claim = "Resting heart rate 92 bpm, above the usual 60"
    first = _plain(entry("same_a", claim))
    second = _plain(entry("same_b", claim))
    assert (first.category, first.source_app) == (second.category, second.source_app), (
        "the fixture has to agree in category and app, or it is A04 again"
    )
    view = _view([first, second])

    part = _read(view, _wake("same_a", "same_b"))

    listed = cast(list[dict[str, object]], _menu(part)["entries"])
    assert [item["id"] for item in listed] == ["same_a", "same_b"], "two records, two lines"
    assert listed[0]["preview"] == listed[1]["preview"], "the previews really are identical"
    assert [item["id"] for item in _details(part)] == ["same_a", "same_b"], (
        "naming both ids must read both records, not one record twice"
    )
    assert part.coverage.read_in_full("same_a"), "the first is a read, not a mention"
    assert part.coverage.read_in_full("same_b"), "and so is the second"


def test_a_defeated_claim_is_carried_beside_the_entry_that_prevails_over_it() -> None:
    # A05: a contradicted record is not deleted (rule 10), so the record and the correction have to
    # reach the model together. The mark is rendered on the entry that lost, naming the one that
    # prevails; a decision handed only the record would revive what was already denied.
    older = _plain(entry("older", "Dinner is at seven")).model_copy(
        update={
            "origin": Origin.APP,
            "links": (Link(kind=LinkKind.CONTRADICTS, to="newer"),),
            "times": Times(first_seen=at(-2), last_seen=at(-2), last_changed=at(-2), stated=at(-2)),
        }
    )
    newer = _plain(entry("newer", "Dinner is at eight")).model_copy(
        update={
            "origin": Origin.APP,
            "times": Times(first_seen=at(-1), last_seen=at(-1), last_changed=at(-1), stated=at(-1)),
        }
    )
    view = _view([older, newer])

    part = _read(view, _wake("older", "newer"))

    details = {str(item["id"]): item for item in _details(part)}
    assert set(details) == {"older", "newer"}, "both sides of the contradiction are read"
    mark = details["older"]["challenged"]
    assert isinstance(mark, dict)
    assert mark["by"] == "newer", "the mark names the entry that prevails"
    assert "prevails" in str(mark["note"])
    assert "challenged" not in details["newer"], "the prevailing claim is not the marked one"
    for entry_id, rendered in details.items():
        canonical = json.dumps(rendered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
        assert part.coverage.full_render_digests[entry_id] == digest


def test_a_path_or_a_query_is_not_a_reference_the_view_can_resolve() -> None:
    # A15: a file path, an SQL string, another space's id - none of them is an entry id. The lookup
    # answers "no such entry" for each and reads nothing, and the view it is asked of holds this
    # space's entries only, so there is no other space to leak from in the first place.
    view = _view([_plain(entry("named", "A named change"))])
    refs = ("../../etc/passwd", "SELECT * FROM surface", "otherspace:named", "health:e1")

    bundle = lookup_entries(refs, reading.entry_view(view))

    assert bundle.entries == (), "nothing was read for any of them"
    assert sorted(bundle.missing) == sorted(refs), "an unsupported reference is simply not found"
    assert bundle.not_allowed == (), "it is not an entry this view may not read either"

    part = _read(view, _wake(*refs))

    assert _details(part) == [], "a wake naming only unsupported references expands nothing"
    assert _lines(part) == ["named"], "the menu still shows the space, and only the space"


def test_a_sensitive_entry_the_menu_only_lists_still_labels_the_request() -> None:
    # A16: the label set is worked out over what both blocks carry, so an entry that appears as a
    # menu line alone still makes the request say it holds that kind of thing - and an engine
    # without clearance is refused before the text is sent rather than after. The refusal itself is
    # pinned by ``test_a_menu_reading_is_retried_without_what_the_engine_may_not_read``.
    view = _view([_plain(entry("secret", "Card ending 4417 is the one to use"))])

    part = _read(view, _wake())

    assert part.coverage.full_versions == {}, "nothing was expanded for a wake that names nothing"
    assert _lines(part) == ["secret"]
    assert part.labels == frozenset({"health", "financial", "personal"})


async def test_a_wake_naming_a_departed_entry_reads_nothing_of_it() -> None:
    # A19: the menu format rebuilds each ask from the live surface, so unlike the append-only layout
    # it has no history in which a departed entry's old line could survive - the layout's side of
    # that is pinned by ``test_reduction`` (#1387). What the menu must not do instead is resurrect
    # one: an id still in the store but off the surface is "it exists and you may not read it",
    # never a menu line and never an expansion - so no text of it is sent, and no label has to
    # cover one.
    gone = _plain(entry("gone", "Card ending 4417 is the one to use", retired=True))
    view = _view([_plain(entry("named", "A named change"))], internal=[gone])

    bundle = lookup_entries(("gone", "named"), reading.entry_view(view))

    assert bundle.not_allowed == ("gone",), "a retired id exists; this view may not read it"
    assert bundle.missing == (), "it is not a reference the view cannot resolve at all"
    assert [item.entry_id for item in bundle.entries] == ["named"], "the other id still reads"

    part = _read(view, _wake("gone"))

    assert _lines(part) == ["named"], "the menu lists the live surface, never the store"
    assert _details(part) == [], "a retired id expands nothing"
    assert "4417" not in "".join(block.content for block in part.blocks), (
        "no line of the departed entry is sent, so no label has to cover one"
    )


def test_a_retired_entry_that_names_a_successor_is_not_read_as_it() -> None:
    # ID10: a handover leaves two records, not one. The retired entry keeps its own id and says
    # which entry took its place; the successor is a separate entry, with its own text, read under
    # its own id. So the old id reads as "it exists and you may not read it", with the lifecycle as
    # the reason, and is never resolved to ``replaced_by``: a redirect would hand a decision the
    # successor's text while the read set went on claiming the old id was what it read.
    old = _plain(entry("plan-v1", "Runs on Tuesdays")).model_copy(
        update={
            "lifecycle": Lifecycle(
                state="retired", reason="the new plan replaces it", replaced_by="plan-v2"
            )
        }
    )
    new = _plain(entry("plan-v2", "Runs on Thursdays"))
    view = _view([new], internal=[old])

    # The fixture really is a handover: an off-surface record that names a successor on the
    # surface, so a redirect would have somewhere to go.
    assert old.active is False
    assert old.lifecycle.replaced_by == new.entry_id
    assert [shown.entry_id for shown in view.external] == ["plan-v2"]

    held = reading.entry_view(view)
    bundle = lookup_entries(("plan-v1", "plan-v2"), held)

    assert bundle.not_allowed == ("plan-v1",), "the old id exists; this view may not read it"
    assert held.unreadable["plan-v1"] == "retired", "the lifecycle says why, not a substitute"
    assert bundle.missing == (), "it is not a reference the view cannot resolve at all"
    assert bundle.entry_ids == ("plan-v2",), "the successor reads under its own id, not the old one"
    assert set(bundle.render_digests) == {"plan-v2"}

    part = _read(view, _wake("plan-v1"))

    assert _lines(part) == ["plan-v2"], "the menu lists the live side of the handover only"
    assert _details(part) == [], "the retired id expands nothing, successor or not"
    assert "Tuesdays" not in "".join(block.content for block in part.blocks), (
        "no text of the retired record is sent in its place or its own"
    )


def test_an_event_on_record_whose_ingest_has_committed_nothing_is_not_read_as_an_entry() -> None:
    # A25: an event can be on record while ingest has committed no entry for it - a waking
    # ``user.request`` is exactly that, since intake may keep a fact from it and no entry holds it
    # (#1695). The reading's only authority is the committed view, so such an id reads as absent:
    # it is not in the catalogue, nothing is expanded for it, and a lookup says "no such entry"
    # rather than "you may not read it". Nothing is invented to stand in for it, and nothing is
    # written back into the view the reading was given.
    recorded = "evt_only_in_the_record"
    view = _view([_plain(entry("named", "A named change"))], waking_requests=(recorded,))
    entries_before = dict(view.entries)

    part = _read(view, _wake(recorded))

    assert _lines(part) == ["named"], "the catalogue is the committed surface, never the record"
    assert _details(part) == [], "an event with no committed entry expands nothing"
    assert part.coverage.full_versions == {}
    assert not any(recorded in block.content for block in part.blocks), (
        "no block names it, so nothing has to be accounted for as read"
    )

    bundle = lookup_entries((recorded,), reading.entry_view(view))

    assert bundle.missing == (recorded,), "no committed entry: it is not a thing this view holds"
    assert bundle.not_allowed == (), "it is not an entry this view refuses either"
    assert dict(view.entries) == entries_before, "the reading wrote no entry into the view it read"


def test_the_required_lines_alone_can_outgrow_the_menu_and_it_says_so() -> None:
    # A37: the entries a wake requires can be more than the menu holds. The menu must stay inside
    # its own budget and state the true total rather than overflow or quietly list a shorter
    # catalogue; the details beside it carry every required entry in full, over the details budget
    # if need be. The two bounds are independent, so a fixture built of required entries only is
    # the one case that shows both at once.
    required = [
        _plain(entry(f"m{index:02d}", f"Required {index} " + "x" * 300)) for index in range(80)
    ]
    view = _view(required)

    part = _read(view, _wake(*(item.entry_id for item in required)))

    header = _menu(part)["menu"]
    assert isinstance(header, dict)
    assert header["visible_total"] == 80
    assert 0 < header["menu_shown"] < header["visible_total"], "the fixture has to truncate"
    assert header["menu_incomplete"] is True, "a bound the header does not state is a silent drop"
    assert estimate_tokens(_block(part, SURFACE_MENU_EXTERNAL)) <= MENU_TOKENS

    carried = [item["id"] for item in _details(part)]
    assert carried == [item.entry_id for item in required], "every required entry, in full"
    assert estimate_tokens(_block(part, SURFACE_DETAILS_EXTERNAL)) > DETAILS_TOKENS
    assert all(part.coverage.read_in_full(item.entry_id) for item in required)


async def _request_naming(
    entries: Sequence[Entry], refs: Sequence[str], *, layouts: SurfaceLayouts | None = None
) -> AskRequest:
    """The menu request ``_request`` builds, for a wake that names ``refs`` rather than one id."""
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
        menu_reading=True,
    )
    await commander.wake(SPACE, woke(refs=tuple(refs)))
    assert len(agent.requests) == 1, "a menu reading adds no second business ask"
    return agent.requests[0]


async def test_a_new_session_of_five_hundred_entries_sends_exactly_the_two_it_selected() -> None:
    # ID07: the row's own scale and its own list of carriers - a new session, 500 memories, two
    # selected ids. Exactly those two are in the details, and no other entry's body reaches a
    # block, an attachment, the replayed history, the question, or any other field of the request.
    # Every body's distinguishing word sits past the 100-character preview on purpose: a menu line
    # may show a preview, so a marker inside one would test the preview's cut, not a leak.
    entries = [
        _plain(entry(f"e{index:03d}", "x" * 120 + f" marker{index:03d}")) for index in range(500)
    ]
    view = _view(entries)

    request = await _request_naming(entries, ("e000", "e001"))
    part = _read(view, _wake("e000", "e001"))

    details = json.loads(_request_block(request, SURFACE_DETAILS_EXTERNAL))
    assert [item["id"] for item in details] == ["e000", "e001"], "exactly the ids the wake selected"
    assert sorted(part.coverage.full_versions) == ["e000", "e001"], (
        "a new session reads nothing in full that it did not select"
    )
    assert request.attachments == (), "no file travels with a menu reading"
    assert request.history == (), "a new session replays no earlier conversation"

    carriers = {"block " + block.label: block.content for block in request.context}
    carriers["instructions"] = request.instructions
    carriers["question"] = request.question
    carriers["the whole request"] = repr(request)
    assert "marker000" in carriers["the whole request"], "the sweep can see a body it should see"
    for index in range(2, 500):
        marker = f"marker{index:03d}"
        for label, text in carriers.items():
            assert marker not in text, f"{marker} reached {label}"


def test_a_must_entry_past_the_budget_arrives_with_its_data_and_holder_whole() -> None:
    # A06: the row is about one entry that alone outgrows the details budget, and what it claims is
    # about content — the claim, the structured ``data`` and the holder all arrive whole. A block
    # that is merely large says nothing about a truncation: a cut that leaves the block still over
    # the budget would pass a size-only check, so every field is read back rather than measured.
    from ppma.core.surface.entry import Claim, Hold

    agenda = _body(2000)
    text = "The named change"
    item = _plain(entry("named", text)).model_copy(
        update={
            "claim": Claim(
                text=f"{text} {_body(4000)}",
                data={"agenda": agenda, "room": "B12", "seats": 12, "firm": True},
            ),
            "hold": Hold(
                work="the whole agenda",
                holder="user",
                strength="soft",
                who="alex",
                event_id="ev1",
                held_since=at(-1),
            ),
        }
    )
    view = _view([item])

    part = _read(view, _wake("named"))

    assert estimate_tokens(_block(part, SURFACE_DETAILS_EXTERNAL)) > DETAILS_TOKENS, (
        "the fixture has to overflow the budget or it proves nothing"
    )
    (shown,) = _details(part)
    assert shown["id"] == "named"
    assert shown["text"] == item.claim.text, "the claim is whole, not a prefix of itself"
    assert shown["data"] == {"agenda": agenda, "room": "B12", "seats": 12, "firm": True}
    holder = shown["holder"]
    assert isinstance(holder, dict)
    assert (holder["work"], holder["holder"], holder["strength"]) == (
        "the whole agenda",
        "user",
        "soft",
    )
    assert holder["who"] == "alex"
    note = holder["note"]
    assert isinstance(note, str)
    assert note, "rule 15's note rides with the holder, or the model gets the facts without it"
    assert part.coverage.read_in_full("named")


def test_the_optional_entries_give_way_when_the_must_entry_alone_outgrows_the_budget() -> None:
    # A06: "optional entries give way" is a claim about the arrangement where the must entry has
    # already spent the whole budget. One wake is read twice over one space, differing only in how
    # large the named entry is: the optionals are candidates in both readings, so the tight one
    # shows the budget refusing them rather than a fixture that never tendered them at all.
    optional = [_plain(entry(f"opt{index}", f"Optional note {index}")) for index in range(3)]
    wake = _wake("named", text="optional note")

    roomy = _read(_view([_plain(entry("named", "The named change")), *optional]), wake)
    assert [item["id"] for item in _details(roomy)] == ["named", "opt0", "opt1", "opt2"], (
        "the optionals are tendered here, or the tight reading below proves nothing"
    )

    tight = _read(_view([_long("named", "The named change", words=4000), *optional]), wake)

    assert estimate_tokens(_block(tight, SURFACE_DETAILS_EXTERNAL)) > DETAILS_TOKENS
    assert [item["id"] for item in _details(tight)] == ["named"], "only the must is funded"
    assert tight.coverage.read_in_full("named")
    for item in optional:
        assert item.entry_id in _lines(tight), "a previable entry is still listed in the menu"
        assert tight.coverage.read_in_full(item.entry_id) is False


async def test_a_menu_wake_writes_nothing_and_dispatches_nothing() -> None:
    """A33, ID13: the build reads and renders; the store is untouched and no tool is reached.

    The row's three clauses, at the layer that does the building. Nothing authoritative may move
    (the store's version and key set are the whole of it), no second ask may be spent, and no
    command or work slot may be written - a build that ran a tool to fill its details would need
    one of those, because a dispatch is a record before it is a call. The zeros are made
    non-vacuous by the reading itself: the menu must list the entries and the details must carry
    the one the wake named, so the reading that wrote nothing is a reading that ran.
    """
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health."})
    entries = [_plain(entry("named", "A named change")), *_long_fillers(4)]
    await seed(state, SPACE, [entry_delta(item) for item in entries])
    version_before = await state.version(SPACE)
    keys_before = [record.key for record in await state.list(SPACE)]
    agent = FakeAgent({"command.decide": decide(review="Nothing to do.")}, clock=clock)
    commander = Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        menu_reading=True,
    )

    await commander.wake(SPACE, woke(refs=("named",)))

    assert len(agent.requests) == 1, "a menu reading adds no second business ask"
    assert await state.version(SPACE) == version_before, "the build committed something"
    assert [record.key for record in await state.list(SPACE)] == keys_before, (
        "the build added, removed or replaced a record"
    )
    keys_after = [record.key for record in await state.list(SPACE)]
    assert not [key for key in keys_after if key.startswith(("commands/", "work/"))], (
        "a dispatch is a record before it is a call, so no record means no tool ran"
    )
    request = agent.requests[0]
    assert request.context, "the ask carried nothing to decide from"
    menu = next(b for b in request.context if b.label == SURFACE_MENU_EXTERNAL)
    details = next(b for b in request.context if b.label == SURFACE_DETAILS_EXTERNAL)
    assert "named" in menu.content, "the menu listed no entries, so the build did nothing"
    assert "A named change" in details.content, "the named entry was not expanded in full"


def _garden(count: int) -> list[Entry]:
    """``count`` entries that all answer the one word the wake says (row ID12's measurement)."""
    return [
        _plain(entry(f"note-{index:02d}", f"Garden note {index} ties up the trellis"))
        for index in range(count)
    ]


def test_a_page_of_matching_hits_expands_only_the_top_candidates() -> None:
    """ID12 (#1919): a search page is a catalogue, not a reading list (handoff §5.2).

    Every one of twenty entries answers "trellis", so every one is a hit the slice ranks, and the
    details budget could hold a dozen of them. Expanding the remainder till the budget filled made
    ``details_shown`` report the whole page as read and cost the ask 7032 characters of details
    where the reading task needed three entries (1055): §5.2 asks for 只对少量高相关候选展开全文 /
    其余留在 menu, and a budget that is a ceiling rather than a target. The rest of the page stays
    in the menu, where a line is a pointer, not evidence of having read it (§6.1).
    """
    notes = _garden(20)
    part = _read(_view(notes), _wake(text="trellis"))

    expanded = [str(row["id"]) for row in _details(part)]
    assert len(expanded) == OPTIONAL_PREFETCH_TOP_K, "the page was expanded past its top candidates"
    assert set(expanded) == {item.entry_id for item in notes[:OPTIONAL_PREFETCH_TOP_K]}, (
        "the expanded entries are not the ones the slice ranks first"
    )
    assert len(_lines(part)) == 20, "every hit still has a menu line, so nothing was lost"
    header = _menu(part)["menu"]
    assert isinstance(header, dict)
    assert header["details_shown"] == len(expanded), (
        "the header claims more was read than the details block rendered"
    )


def test_an_entry_near_its_expiry_is_expanded_below_the_top_candidates() -> None:
    """ID12: the tail is ``decide_slice.due``, so narrowing it did not drop the entries that matter.

    A hit the top candidates do not reach is still worth expanding when a decision can still act on
    it before its ``until`` (``due``); one whose expiry is past that window is not, and stays a
    menu line like the rest of the page.
    """
    notes = _garden(20)
    plain = _read(_view(notes), _wake(text="trellis"))
    plain_ids = {str(row["id"]) for row in _details(plain)}

    soon = list(notes[:-1])
    soon.append(notes[-1].model_copy(update={"until": at(6)}))
    near = _read(_view(soon), _wake(text="trellis"))
    near_ids = {str(row["id"]) for row in _details(near)}
    assert near_ids - plain_ids == {notes[-1].entry_id}, (
        "an entry expiring within the day was not expanded although a decision can still act on it"
    )
    assert plain_ids <= near_ids, "the due entry displaced a candidate the plain surface expanded"

    far = list(notes[:-1])
    far.append(notes[-1].model_copy(update={"until": at(48)}))
    far_ids = {str(row["id"]) for row in _details(_read(_view(far), _wake(text="trellis")))}
    assert far_ids == plain_ids, (
        "an entry expiring past the window was expanded, so the tail is not ``due``"
    )
