"""The surface slice the stages that create entries read (#1114, after #950).

Jurisdiction, burst jurisdiction, batch jurisdiction and the one-ask intake used to carry both
whole surfaces: on the owner's install each ask was 163-497k input tokens under the space's ingest
lock, because nothing the stage controls bounded a surface the trim pass keeps near a threshold
that ratchets up with it. These asks now read the part of the surface closest to what they judge,
under ``JURISDICTION_SLICE_TOKENS``; a surface that fits is still read whole, so nothing changes
until the surface outgrows the budget.

The slice keeps what closeness alone would miss: the entries PPMA has work open on, the entries
that hold work (ADR-0039) and the durable profile tier, whatever words the records use.
"""

from collections.abc import Mapping
from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.flow.labels import Labeller
from ppma.core.ingestor import closeness, jurisdiction_slice, prompts
from ppma.core.ingestor.jurisdiction_slice import JURISDICTION_SLICE_TOKENS
from ppma.core.ingestor.surfaces import Surfaces, Thresholds
from ppma.core.surface.entry import Entry, EventSource, Handle, Hold, Tier
from ppma.core.surface.render import render_surface
from ppma.core.surface.size import measure
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    build,
    entry,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    tasks,
    user_request,
    write,
)

pytestmark = pytest.mark.anyio

MEAL = EventSource(app="diet", type="diet.meal_logged")
VISIT = EventSource(app="clinic", type="clinic.visit")

SCRIPT = {
    "ingest.gate": gate("digest", ["fact"], "a logged meal"),
    "ingest.extract": extract(record("fact", "Lunch of 1200 kcal", kcal=1200)),
    "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
}


def _shaped(item: Entry, source: EventSource) -> Entry:
    return item.model_copy(update={"shaped_by": (source,)})


def _body(words: int = 300) -> str:
    """Enough unrelated words to make one entry cost a budget's worth of dozens."""
    return " ".join(f"errand{index}" for index in range(words))


def _fillers(count: int, words: int = 300) -> list[Entry]:
    """Unrelated entries, each long enough that a few dozen outgrow the budget."""
    body = _body(words)
    return [
        _shaped(entry(f"f{index:04d}", text=f"Unrelated note {index} {body}"), MEAL)
        for index in range(count)
    ]


def _sharing_fillers(count: int, words: int = 300) -> list[Entry]:
    """Entries sharing the event's words and app: on closeness alone they would fill the budget."""
    body = _body(words)
    return [
        _shaped(entry(f"f{index:04d}", text=f"Lunch of 1200 kcal {body}", source_app="diet"), MEAL)
        for index in range(count)
    ]


def _surface(*entries: Entry, work: Mapping[str, Any] | None = None) -> Surfaces:
    return Surfaces({item.entry_id: item for item in entries}, work or {}, Thresholds({}, 0.5))


def _labeller() -> Labeller:
    """A labeller that calls ``clinic`` events health and everything else general."""
    visit = EventTypeDecl(
        type="clinic.visit", description="A visit.", payload_schema={}, sensitivity="health"
    )
    clinic = AppManifest(app="clinic", version="1", display_name="Clinic", emits=(visit,))
    meal = EventTypeDecl(
        type="diet.meal_logged", description="A meal.", payload_schema={}, sensitivity="general"
    )
    diet = AppManifest(app="diet", version="1", display_name="Diet", emits=(meal,))
    return Labeller(manifests={"clinic": clinic, "diet": diet}, owner_labels={})


def _asked(agent: Any, task: str) -> tuple[str, str]:
    """One request's instructions and the text of its two surface blocks."""
    request = next(item for item in agent.requests if item.task == task)
    blocks = [block.content for block in request.context if block.label.startswith("SURFACE_")]
    return request.instructions, "".join(blocks)


async def test_jurisdiction_reads_the_slice_under_the_budget_not_the_whole_surface() -> None:
    """The ask carries the entries the records come near, and stops at the budget."""
    ingestor, agent, state = build(SCRIPT)
    await seed(state, _shaped(entry("related", text="Lunch of 1200 kcal"), MEAL), *_fillers(80))

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    instructions, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "related"' in shown
    assert '"id": "f0079"' not in shown, "the surface's last entry is not in the slice"
    assert prompts.SURFACE_SLICE_ADDITION in instructions


async def test_a_small_surface_is_read_whole_and_never_called_a_slice() -> None:
    """Nothing changes below the budget: the same entries, and no note about a part (#950)."""
    ingestor, agent, state = build(SCRIPT)
    await seed(
        state,
        _shaped(entry("related", text="Lunch of 1200 kcal"), MEAL),
        _shaped(entry("spare", text="A quiet diary page"), MEAL),
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    instructions, shown = _asked(agent, prompts.JURISDICTION)
    assert prompts.SURFACE_SLICE_ADDITION not in instructions
    assert '"id": "related"' in shown
    assert '"id": "spare"' in shown


async def test_the_work_the_core_holds_stays_without_a_shared_word() -> None:
    """A command in flight, a held entry and a profile entry are seen whatever the event says."""
    ingestor, agent, state = build(SCRIPT)
    await seed(
        state,
        _shaped(entry("pending", text="A quiet diary page", source_app="diary"), MEAL),
        _shaped(
            entry("held", text="A note about a parcel").model_copy(
                update={"hold": Hold(work="w1", holder="ppma", event_id="e1", held_since=at(-2))}
            ),
            MEAL,
        ),
        _shaped(entry("durable", text="Prefers mornings", tier=Tier.PROFILE), MEAL),
        *_fillers(80),
    )
    await write(
        state,
        SPACE,
        [
            Delta(
                "surface/work/c1",
                {
                    "kind": "command",
                    "id": "c1",
                    "about": ["pending"],
                    "type": "diary.digest",
                    "title": "a query",
                    "issued_at": at(-1).isoformat(),
                    "status": "open",
                },
            )
        ],
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert '"id": "pending"' in shown
    assert '"id": "held"' in shown
    assert '"id": "durable"' in shown


async def test_kept_entries_survive_a_surface_that_shares_the_events_words() -> None:
    """Kept entries are packed first, not merely weighted (#1114, review F1).

    The event's every word is shared by eighty other entries of its own app, so closeness alone
    would fill the budget before the work PPMA has open, the held entry and the profile — and
    each kept entry is long enough that the gap the fillers leave cannot take it.
    """
    ingestor, agent, state = build(SCRIPT)
    await seed(
        state,
        _shaped(entry("pending", text=f"A quiet diary page {_body()}", source_app="diary"), MEAL),
        _shaped(
            entry("held", text=f"A note about a parcel {_body()}").model_copy(
                update={"hold": Hold(work="w1", holder="ppma", event_id="e1", held_since=at(-2))}
            ),
            MEAL,
        ),
        _shaped(entry("durable", text=f"Prefers mornings {_body()}", tier=Tier.PROFILE), MEAL),
        *_sharing_fillers(80),
    )
    await write(
        state,
        SPACE,
        [
            Delta(
                "surface/work/c1",
                {
                    "kind": "command",
                    "id": "c1",
                    "about": ["pending"],
                    "type": "diary.digest",
                    "title": "a query",
                    "issued_at": at(-1).isoformat(),
                    "status": "open",
                },
            )
        ],
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "f0079"' not in shown, "the surface is past the budget, so this is a slice"
    assert '"id": "pending"' in shown
    assert '"id": "held"' in shown
    assert '"id": "durable"' in shown


async def test_a_record_the_event_does_not_name_still_finds_its_entry() -> None:
    """The slice is picked for the records as well as the events (#1114, review F2).

    The event says nothing about a parcel; the record extract made of it does, so the entry the
    record is about is found even though no event word reaches it.
    """
    script = {
        "ingest.gate": gate("digest", ["fact"], "a logged meal"),
        "ingest.extract": extract(record("fact", "A parcel of books arrived")),
        "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
    }
    ingestor, agent, state = build(script)
    await seed(
        state, _shaped(entry("parcel", text="A parcel of books is due"), MEAL), *_fillers(80)
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "f0079"' not in shown, "the surface is past the budget, so this is a slice"
    assert '"id": "parcel"' in shown


async def test_a_profile_tier_past_the_budget_still_leaves_room_for_the_records_entry() -> None:
    """The kept entries take half the budget at most (#1114, review F4).

    Sixty durable preferences alone outgrow the slice, and the entry the record names is as long
    as one of them: without the half kept for the entries the ask is about, the model would see
    nothing but the profile and create the entry the record needs.
    """
    script = {
        "ingest.gate": gate("digest", ["fact"], "a logged meal"),
        "ingest.extract": extract(record("fact", "A parcel of books arrived")),
        "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
    }
    ingestor, agent, state = build(script)
    await seed(
        state,
        _shaped(entry("parcel", text=f"A parcel of books is due {_body()}"), MEAL),
        *[
            _shaped(
                entry(f"p{index:04d}", text=f"A durable preference {_body()}", tier=Tier.PROFILE),
                MEAL,
            )
            for index in range(60)
        ],
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "p0059"' not in shown, "the profile tier alone is past the budget"
    assert '"id": "parcel"' in shown


async def test_a_profile_tier_that_shares_the_words_cannot_push_the_work_entries_out() -> None:
    """The open work and the held entries are outside the profile's share (#1114, review F6).

    The profile entries share the event's words and app, so they outrank the entry a command is
    about; it shares nothing, so only its being outside the share keeps it in the slice.
    """
    ingestor, agent, state = build(SCRIPT)
    await seed(
        state,
        _shaped(entry("pending", text=f"A quiet diary page {_body()}", source_app="diary"), MEAL),
        *[
            _shaped(
                entry(f"p{index:04d}", text=f"Lunch of 1200 kcal {_body()}", tier=Tier.PROFILE),
                MEAL,
            )
            for index in range(60)
        ],
    )
    await write(
        state,
        SPACE,
        [
            Delta(
                "surface/work/c1",
                {
                    "kind": "command",
                    "id": "c1",
                    "about": ["pending"],
                    "type": "diary.digest",
                    "title": "a query",
                    "issued_at": at(-1).isoformat(),
                    "status": "open",
                },
            )
        ],
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "p0059"' not in shown, "the profile tier alone is past the share"
    assert '"id": "pending"' in shown


async def test_record_field_names_are_not_closeness_words() -> None:
    """A record scores for its words, not for being a record (#1114, review F5).

    An entry that merely uses the word "text" or "data" shares nothing with a record whose
    category and text say something else; on the field names alone it would outrank the fillers.
    """
    script = {
        "ingest.gate": gate("digest", ["fact"], "a logged meal"),
        "ingest.extract": extract(record("fact", "A parcel of books arrived")),
        "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
    }
    ingestor, agent, state = build(script)
    await seed(
        state,
        _shaped(entry("field", text=f"The text data field of a form {_body(340)}"), MEAL),
        *_fillers(80),
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "f0000"' in shown, "the fillers are in, so the budget is spent"
    assert '"id": "field"' not in shown


async def test_the_surface_is_measured_once_for_the_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The slice, its ``sliced`` flag and the resistance framing share one measurement (#1114,
    review F8): measuring renders the whole surface, and this is the surface it costs most on."""
    calls: list[int] = []
    measured = Surfaces.size

    def counted(self: Surfaces, *, work_answers: bool = True) -> int:
        calls.append(1)
        return measured(self, work_answers=work_answers)

    monkeypatch.setattr(Surfaces, "size", counted)
    ingestor, agent, state = build(SCRIPT)
    await seed(state, _shaped(entry("related", text="Lunch of 1200 kcal"), MEAL), *_fillers(80))

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    # The gate's slice, this ask's slice (its ``sliced`` flag and the resistance framing read
    # that one), and the proposal's basis after the answer is applied: one per stage.
    assert len(calls) == 3


async def test_the_entry_holding_an_items_handle_is_in_the_slice() -> None:
    """An item another app names is the entry that holds its handle (ADR-0046, #1114 F10).

    The record names the item by id only, in its data; the entry that holds the handle shares no
    word with it and is long enough that the fillers' slack cannot take it.
    """
    script = {
        "ingest.gate": gate("digest", ["fact"], "a logged meal"),
        "ingest.extract": extract(record("fact", "A parcel of books arrived", item="itm-77")),
        "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
    }
    ingestor, agent, state = build(script)
    await seed(
        state,
        _shaped(
            entry("holder", text=f"A quiet errand {_body()}").model_copy(
                update={
                    "handles": (
                        Handle(app="list", item_id="itm-77", event_id="e1", seen_at=at(-2)),
                    )
                }
            ),
            MEAL,
        ),
        *_sharing_fillers(80),
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    _, shown = _asked(agent, prompts.JURISDICTION)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "f0079"' not in shown, "the surface is past the budget, so this is a slice"
    assert '"id": "holder"' in shown


def test_a_handle_id_scores_like_the_entry_id() -> None:
    """The gate's ranking has no ``must``: a handle id must lift its entry by score (#1114 F10)."""
    holder = _shaped(
        entry("holder", text=f"A quiet errand {_body()}").model_copy(
            update={
                "handles": (Handle(app="list", item_id="itm-77", event_id="e1", seen_at=at(-2)),)
            }
        ),
        MEAL,
    )
    surfaces = _surface(holder, *_fillers(80))
    named = message(payload={"item": "itm-77"})

    external, internal = closeness.select(
        surfaces, closeness.queries((named,)), budget=JURISDICTION_SLICE_TOKENS
    )
    shown = render_surface(external, surfaces.open_work) + render_surface(
        internal, surfaces.open_work
    )

    assert '"id": "holder"' in shown


async def test_a_retry_does_not_measure_the_surface_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused ask's retry renders the permitted entries once, without measuring the surface
    again (#1114, review F11)."""
    calls: list[int] = []
    measured = Surfaces.size

    def counted(self: Surfaces, *, work_answers: bool = True) -> int:
        calls.append(1)
        return measured(self, work_answers=work_answers)

    monkeypatch.setattr(Surfaces, "size", counted)
    surfaces = _surface(
        _shaped(entry("health-note", text="Lunch of 1200 kcal", source_app="clinic"), VISIT),
        _shaped(entry("meal-note", text="Lunch of 1200 kcal", source_app="diet"), MEAL),
        *_fillers(80),
    )
    sliced = jurisdiction_slice.part(
        surfaces, _labeller(), (message(),), now=at(), task=prompts.JURISDICTION
    )
    taken = len(calls)

    blocks, _, _ = sliced.less(frozenset({"general"}))

    assert len(calls) == taken, "the retry does not measure the surface"
    assert "".join(block.content for block in blocks)


def test_a_burst_slice_follows_every_event_of_the_burst() -> None:
    """The burst is judged as one ask: each event's entry is scored for it (#859, #1114).

    With room in the budget, an entry either event comes near is in the slice. A burst whose
    events alone outgrow the budget is filled by score across all of them, so this is coverage
    while the budget lasts, not a per-event share (review F7).
    """
    diet = _shaped(entry("diet-note", text="A lunch of 1200 kcal", source_app="diet"), MEAL)
    clinic = _shaped(
        entry("clinic-note", text="A blood pressure reading", source_app="clinic"), VISIT
    )
    surfaces = _surface(diet, clinic, *_fillers(80))
    second = message(
        message_id="01J0000000000000000000EV02",
        kind="clinic.visit",
        app="clinic",
        payload={"bp": 150},
    )

    part = jurisdiction_slice.part(
        surfaces, _labeller(), (message(), second), now=at(), task=prompts.BURST_JURISDICTION
    )
    shown = "".join(block.content for block in part.blocks)

    assert '"id": "diet-note"' in shown
    assert '"id": "clinic-note"' in shown


def test_a_sliced_part_is_reduced_from_the_permitted_entries() -> None:
    """ADR-0033 #447: a refusal re-picks the slice from the permitted entries, under the budget."""
    labeller = _labeller()
    health = _shaped(entry("health-note", text="Lunch of 1200 kcal", source_app="clinic"), VISIT)
    meal = _shaped(entry("meal-note", text="Lunch of 1200 kcal", source_app="diet"), MEAL)
    surfaces = _surface(health, meal, *_fillers(80))

    whole = surfaces.part(labeller, now=at(), task=prompts.JURISDICTION)
    sliced = jurisdiction_slice.part(
        surfaces, labeller, (message(),), now=at(), task=prompts.JURISDICTION
    )
    shown = "".join(block.content for block in sliced.blocks)

    assert '"id": "health-note"' in shown
    assert '"id": "meal-note"' in shown
    assert whole.sliced is False
    assert sliced.sliced is True

    blocks, labels, withheld = sliced.less(frozenset({"general"}))
    kept = "".join(block.content for block in blocks)

    assert '"id": "health-note"' not in kept
    assert '"id": "meal-note"' in kept
    assert measure(kept, "") <= JURISDICTION_SLICE_TOKENS
    assert "health" not in labels
    assert any("health-note" in name for name in withheld.entries)


def test_the_slice_is_deterministic() -> None:
    surfaces = _surface(_shaped(entry("a", text="Lunch of 1200 kcal"), MEAL), *_fillers(80))
    first = jurisdiction_slice.part(
        surfaces, _labeller(), (message(),), now=at(), task=prompts.JURISDICTION
    )
    second = jurisdiction_slice.part(
        surfaces, _labeller(), (message(),), now=at(), task=prompts.JURISDICTION
    )
    assert [block.content for block in first.blocks] == [block.content for block in second.blocks]


async def test_the_one_ask_intake_reads_the_slice_too() -> None:
    """A user's words get the same bounded read (#858's path, #1114)."""
    ingestor, agent, state = build(
        {"ingest.intake": {"records": [], "apply": [], "deviations": []}}
    )
    await seed(state, _shaped(entry("related", text="Plan my week"), MEAL), *_fillers(80))

    await ingestor.ingest(SPACE, user_request(), skip_gate=True, decision_id=DECISION)

    assert tasks(agent) == ["ingest.intake"]
    instructions, shown = _asked(agent, prompts.INTAKE)
    assert measure(shown, "") <= JURISDICTION_SLICE_TOKENS
    assert '"id": "related"' in shown
    assert prompts.SURFACE_SLICE_ADDITION in instructions


async def test_a_moderate_intake_view_is_bounded_before_it_reaches_the_engine() -> None:
    found = _surface(*_fillers(30, words=200))
    assert 8_000 < found.size() < 32_000
    selected = jurisdiction_slice.part(
        found, _labeller(), [message()], now=at(0), task=prompts.INTAKE
    )
    assert selected.sliced
    assert sum(len(block.content) for block in selected.blocks) < 32_000
