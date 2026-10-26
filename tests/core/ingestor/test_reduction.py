"""A refused ask retried once with less context (#447, ADR-0033 decision 9).

An engine is never sent a label it is not cleared for. When what it may not see is surface
entries, the stage asks again from a rendering of the permitted entries alone — never with a
lower stamp on the same content — and the decision's basis names what it left out. Everything
the ask carries besides the surface (the event, its attachments, a question, open work's
answers) keeps the refusal: those are not the Core's to drop.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from ppma.core import filters as intake_filters
from ppma.core.decisions import Delta
from ppma.core.flow.state import label_delta
from ppma.core.ingestor import Ingestor, SurfaceProposal, prompts
from ppma.core.ingestor.ingestor import Prepared
from ppma.core.ingestor.progress import GateCheckpoint
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.records import SYSTEM_SPACE, manifest_key
from ppma.core.surface.entry import Entry, EventSource, Link, LinkKind
from ppma.core.surface.layout import (
    SEPARATOR,
    SURFACE_EXTERNAL,
    SURFACE_INTERNAL,
    SurfaceLayouts,
)
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import EngineTrust, TrustLevel
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.envelope import Message, ResourceRef
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    clock,
    entry,
    extract,
    gate,
    ids,
    intake,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    tasks,
    user_request,
    write,
)

MEAL = EventSource(app="diet", type="diet.meal_logged")
VISIT = EventSource(app="clinic", type="clinic.visit")


def _manifest(app: str, kind: str, sensitivity: str) -> AppManifest:
    declared = EventTypeDecl(
        type=kind, description="An event.", payload_schema={}, sensitivity=sensitivity
    )
    return AppManifest(app=app, version="1", display_name=app.title(), emits=(declared,))


def _build(
    script: Mapping[str, Any], *, layouts: SurfaceLayouts | None = None
) -> tuple[Ingestor, FakeAgent, InMemoryStateStore]:
    """An Ingestor behind a general-only engine: only ``general`` asks are sent."""
    store = InMemoryStateStore(clock=clock)
    agent = FakeAgent(script, clock=clock)
    ingestor = Ingestor(
        store,
        ClearedAgent(agent, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(store),
        clock=clock,
        ids=ids(),
        layouts=layouts,
    )
    return ingestor, agent, store


def _routed(
    gate_script: Mapping[str, Any], script: Mapping[str, Any]
) -> tuple[Ingestor, FakeAgent, FakeAgent, InMemoryStateStore]:
    """An Ingestor whose gate runs on a cleared-for-all engine, the other stages behind a
    general-only one: bootstrap can route each task to its own engine (#447 review F2)."""
    store = InMemoryStateStore(clock=clock)
    gate_engine = FakeAgent(gate_script, clock=clock)
    engine = FakeAgent(script, clock=clock)
    agent = RoutingAgent(
        {"ingest.gate": ClearedAgent(gate_engine, EngineTrust.of(TrustLevel.LOCAL))},
        default=ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
    )
    ingestor = Ingestor(store, agent, PluginRegistry(store), clock=clock, ids=ids())
    return ingestor, gate_engine, engine, store


async def _seed(
    state: InMemoryStateStore,
    *entries: Entry,
    work: Sequence[Delta] = (),
    filters: Sequence[Delta] = (),
) -> None:
    await write(
        state,
        SYSTEM_SPACE,
        [
            Delta(
                manifest_key("diet"), _manifest("diet", "diet.meal_logged", "general").model_dump()
            ),
            Delta(
                manifest_key("clinic"), _manifest("clinic", "clinic.visit", "health").model_dump()
            ),
        ],
    )
    await seed(state, *entries)
    # The owner's label for the user's own words: general, else they count as sensitive.
    await write(state, SPACE, [label_delta("user.request", "general", at=at()), *work, *filters])


async def _ingest(
    script: Mapping[str, Any],
    *entries: Entry,
    message_: Message | None = None,
    skip_gate: bool = False,
    work: Sequence[Delta] = (),
) -> tuple[SurfaceProposal, FakeAgent]:
    ingestor, agent, state = _build(script)
    await _seed(state, *entries, work=work)
    proposal = await ingestor.ingest(
        SPACE, message_ or message(), skip_gate=skip_gate, decision_id=DECISION
    )
    return proposal, agent


def _sent(agent: FakeAgent) -> str:
    """Everything the engine physically received: block content and question."""
    return "\n".join(
        "\n".join([request.question, *(block.content for block in request.context)])
        for request in agent.requests
    )


def _meal_entry() -> Entry:
    return entry("e-meal", text="Lunch of 1200 kcal").model_copy(update={"shaped_by": (MEAL,)})


def _health_entry() -> Entry:
    return entry("e-health", text="HbA1c 7.1 percent").model_copy(update={"shaped_by": (VISIT,)})


def _withheld(proposal: SurfaceProposal) -> list[str]:
    return [ref.ref for ref in proposal.basis if ref.kind == "withheld"]


def _script() -> dict[str, Any]:
    return {
        "ingest.gate": gate("digest", ["fact"]),
        "ingest.extract": extract(record("fact", "Lunch of 1200 kcal")),
        "ingest.jurisdiction": jurisdiction(observe(0)),
    }


def _extract_and_judge() -> dict[str, Any]:
    """The stages after the gate, for an engine that is not cleared for the filter rows."""
    return {
        "ingest.extract": extract(record("fact", "Lunch of 1200 kcal")),
        "ingest.jurisdiction": jurisdiction(observe(0)),
    }


def _filter() -> Delta:
    """An intake filter on the clinic's visits: a FILTERS row the gate's reason may quote."""
    found = intake_filters.IntakeFilter(
        filter_id="f1",
        match="clinic:clinic.visit",
        reason="a weekly clinic digest",
        installed_at=at(),
        installed_by="ppma",
    )
    return intake_filters.delta(intake_filters.active_key("f1"), found)


@pytest.mark.anyio
async def test_a_mixed_surface_is_asked_without_its_health_entries() -> None:
    proposal, agent = await _ingest(_script(), _meal_entry(), _health_entry())
    assert proposal.skipped is None
    assert tasks(agent) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    sent = _sent(agent)
    assert "e-health" not in sent
    assert "HbA1c" not in sent
    assert "e-meal" in sent, "the permitted entry is still shown"
    refs = _withheld(proposal)
    assert refs, "the basis names what the ask left out"
    assert all("e-health" in ref and "health" in ref for ref in refs)
    assert [ref.note for ref in proposal.basis if ref.kind == "withheld"] == [
        "decided with less context"
    ] * len(refs)


@pytest.mark.anyio
async def test_jurisdiction_alone_is_retried_without_the_health_entry() -> None:
    proposal, agent = await _ingest(_script(), _meal_entry(), _health_entry(), skip_gate=True)
    assert proposal.skipped is None
    assert tasks(agent) == ["ingest.extract", "ingest.jurisdiction"]
    assert "e-health" not in _sent(agent)
    assert any("e-health" in ref for ref in _withheld(proposal))


@pytest.mark.anyio
async def test_the_users_own_event_is_answered_from_the_permitted_entries() -> None:
    script = {"ingest.intake": intake(record("fact", "Lunch of 1200 kcal"))}
    proposal, agent = await _ingest(
        script,
        _meal_entry(),
        _health_entry(),
        message_=user_request("What did I eat?"),
        skip_gate=True,
    )
    assert proposal.skipped is None
    assert tasks(agent) == ["ingest.intake"]
    assert "e-health" not in _sent(agent)
    assert any("e-health" in ref for ref in _withheld(proposal))


@pytest.mark.anyio
async def test_a_linked_sensitive_entry_is_left_out_with_the_entry_naming_it() -> None:
    linked = _meal_entry().model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="e-health"),)})
    water = entry("e-water", text="Drank 2 litres").model_copy(update={"shaped_by": (MEAL,)})
    proposal, agent = await _ingest(_script(), linked, _health_entry(), water)
    assert proposal.skipped is None
    sent = _sent(agent)
    assert "e-health" not in sent
    assert "e-meal" not in sent, "an entry that links a sensitive one carries it too"
    assert "e-water" in sent
    refs = _withheld(proposal)
    assert any("e-meal" in ref for ref in refs)
    assert any("e-health" in ref for ref in refs)


@pytest.mark.anyio
async def test_an_entry_with_no_provenance_is_left_out() -> None:
    untraced = entry("e-old", text="Something from before provenance")
    proposal, agent = await _ingest(_script(), _meal_entry(), untraced)
    assert proposal.skipped is None
    sent = _sent(agent)
    assert "e-old" not in sent
    assert "Something from before provenance" not in sent
    assert any("e-old" in ref for ref in _withheld(proposal))


@pytest.mark.anyio
async def test_an_uncleared_event_is_a_zero_egress_refusal() -> None:
    clinical = message(kind="clinic.visit", app="clinic", payload={"hba1c": 7.1})
    proposal, agent = await _ingest(_script(), _meal_entry(), _health_entry(), message_=clinical)
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert proposal.refusal.missing == ("health",)
    assert agent.requests == [], "the event alone keeps the ask impossible to send"
    assert _withheld(proposal) == []


@pytest.mark.anyio
async def test_an_untraceable_event_is_a_zero_egress_refusal() -> None:
    unknown = message(kind="mystery.happened", app="mystery")
    proposal, agent = await _ingest(_script(), _meal_entry(), _health_entry(), message_=unknown)
    assert proposal.skipped is not None
    assert agent.requests == []


@pytest.mark.anyio
async def test_an_attachment_keeps_the_refusal() -> None:
    with_file = message(
        resources=(ResourceRef(uri="file:///labs.pdf", mime_type="application/pdf"),)
    )
    proposal, agent = await _ingest(_script(), _meal_entry(), _health_entry(), message_=with_file)
    assert proposal.skipped is not None
    assert agent.requests == [], "an attachment is never proven piece by piece"


def _answered(target: str) -> Delta:
    value: dict[str, Any] = {
        "kind": "command",
        "id": "c1",
        "about": ["e-meal"],
        "target": target,
        "type": f"{target}.read",
        "title": "a query",
        "issued_at": at(-2).isoformat(),
        "status": "answered",
        "answer": {"status": "executed", "result": {"bp": 150}},
        "answered_at": at(-1).isoformat(),
    }
    return Delta("surface/work/c1", value)


@pytest.mark.anyio
async def test_a_sensitive_open_work_answer_keeps_the_refusal() -> None:
    proposal, agent = await _ingest(
        _script(), _meal_entry(), _health_entry(), work=(_answered("clinic"),)
    )
    assert proposal.skipped is not None
    assert agent.requests == [], "open work stays in a reduced surface, so its answer decides"


@pytest.mark.anyio
async def test_a_gate_summary_over_a_surface_the_next_engine_may_not_see_keeps_the_refusal() -> (
    None
):
    script = {
        "ingest.extract": extract(record("fact", "Lunch of 1200 kcal")),
        "ingest.jurisdiction": jurisdiction(observe(0)),
    }
    gate_script = {"ingest.gate": gate(reason="HbA1c 7.1 percent, from the clinic visit")}
    ingestor, gate_engine, engine, state = _routed(gate_script, script)
    await _seed(state, _meal_entry(), _health_entry())
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert gate_engine.requests, "the gate's own engine is cleared for the health entry"
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert [request.task for request in engine.requests] == ["ingest.extract"], (
        "the jurisdiction ask carries the gate's reason as model text, so it is not retried "
        "under a stamp that leaves the entry the reason quotes out"
    )


@pytest.mark.anyio
async def test_a_gate_reason_resting_on_a_filter_row_is_never_sent_without_it() -> None:
    """The gate read a FILTERS row the surface does not carry; its reason may quote it, so the
    jurisdiction engine that may not see the row is never sent the ask (#447 review F3)."""
    gate_script = {"ingest.gate": gate(reason="HbA1c 7.1 percent, from the clinic visit")}
    ingestor, gate_engine, engine, state = _routed(gate_script, _extract_and_judge())
    await _seed(state, _meal_entry(), filters=(_filter(),))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert [request.task for request in gate_engine.requests] == ["ingest.gate"], (
        "the gate's engine is cleared for the filter row"
    )
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert [request.task for request in engine.requests] == ["ingest.extract"], (
        "the reason was written over the filter row, so the ask is stamped with it"
    )


@pytest.mark.anyio
async def test_a_prepared_events_reason_is_stamped_on_the_judge_ask() -> None:
    """The burst path carries the same reason text, stamped the same way (#447 review F3)."""
    gate_script = {"ingest.gate": gate(reason="HbA1c 7.1 percent, from the clinic visit")}
    ingestor, _, engine, state = _routed(gate_script, _extract_and_judge())
    await _seed(state, _meal_entry(), filters=(_filter(),))
    prepared = await ingestor.prepare(SPACE, message(), decision_id=DECISION)
    assert isinstance(prepared, Prepared)
    proposal = await ingestor.judge(SPACE, (prepared,), decision_id=DECISION)
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert [request.task for request in engine.requests] == ["ingest.extract"]


def _resumed(reason: str, labels: tuple[str, ...] | None) -> GateCheckpoint:
    return GateCheckpoint(
        verdict="digest",
        categories=("fact",),
        reason=reason,
        labels=labels,
    )


@pytest.mark.anyio
async def test_a_resumed_checkpoint_labels_its_reason_as_the_gate_asked() -> None:
    """A continuation carries the checkpoint's reason; the checkpoint says what wrote it, so
    an engine that may not see that material is never sent the ask (#447 review F4)."""
    ingestor, agent, state = _build(_extract_and_judge())
    await _seed(state, _meal_entry())
    proposal = await ingestor.ingest(
        SPACE,
        message(),
        skip_gate=False,
        decision_id=DECISION,
        gate=_resumed("HbA1c 7.1 percent", ("general", "health")),
    )
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert [request.task for request in agent.requests] == ["ingest.extract"]


@pytest.mark.anyio
async def test_a_resumed_checkpoint_that_does_not_say_counts_as_every_sensitive_label() -> None:
    """A checkpoint recorded before the field existed is model text of unknown provenance
    (fail closed), so the ask keeps the refusal (#447 review F4)."""
    ingestor, agent, state = _build(_extract_and_judge())
    await _seed(state, _meal_entry())
    proposal = await ingestor.ingest(
        SPACE,
        message(),
        skip_gate=False,
        decision_id=DECISION,
        gate=_resumed("HbA1c 7.1 percent", None),
    )
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert [request.task for request in agent.requests] == ["ingest.extract"]


@pytest.mark.anyio
async def test_a_layout_wired_stage_retries_from_a_plain_subset() -> None:
    """An Ingestor wired with ``SurfaceLayouts`` still retries, but never through the layout
    (#447 review F8): the retry is a plain rendering of the permitted entries, so the base the
    layout built for the full surface is neither inherited by nor extended from it."""
    layouts = SurfaceLayouts()
    # An empty base, as an earlier ask left it: a layout render of today's surface now carries
    # the changes section, a plain render never does.
    for label in (SURFACE_EXTERNAL, SURFACE_INTERNAL):
        layouts.render(SPACE, label, (), {}, at(), task=prompts.JURISDICTION)
    ingestor, agent, state = _build(_script(), layouts=layouts)
    await _seed(state, _meal_entry(), _health_entry())
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.skipped is None
    assert "e-health" not in _sent(agent)
    (retry,) = [request for request in agent.requests if request.task == "ingest.jurisdiction"]
    assert all(SEPARATOR not in block.content for block in retry.context)


@pytest.mark.anyio
async def test_a_resumed_checkpoint_the_engine_may_see_is_asked() -> None:
    """The recorded labels are what the stamp uses, not every sensitive label by default."""
    ingestor, agent, state = _build(_extract_and_judge())
    await _seed(state, _meal_entry())
    proposal = await ingestor.ingest(
        SPACE,
        message(),
        skip_gate=False,
        decision_id=DECISION,
        gate=_resumed("Lunch of 1200 kcal", ("general",)),
    )
    assert proposal.skipped is None
    assert tasks(agent) == ["ingest.extract", "ingest.jurisdiction"]


def test_a_full_surface_part_counts_the_departed_entries_its_layout_still_carries() -> None:
    """#1387: a departed entry's old line stays in the layout's base behind a removal marker,
    so the ask's labels still count it (ADR-0033); without a layout nothing is carried."""
    from ppma.core.flow.labels import Labeller
    from ppma.core.ingestor.surfaces import Surfaces, Thresholds
    from ppma.core.surface.entry import Lifecycle
    from ppma.core.surface.layout import removal_marker

    labeller = Labeller(
        manifests={
            "diet": _manifest("diet", "diet.meal_logged", "general"),
            "clinic": _manifest("clinic", "clinic.visit", "health"),
        },
        owner_labels={},
    )
    layouts = SurfaceLayouts()
    meal, health = _meal_entry(), _health_entry()
    # Enough general entries that one departure stays under the flush share (FLUSH_SHARE).
    meals = [meal.model_copy(update={"entry_id": f"e-meal-{n}"}) for n in range(12)]

    def part(*entries: Entry, wired: SurfaceLayouts | None) -> Any:
        surfaces = Surfaces(
            {item.entry_id: item for item in (*meals, *entries)},
            {},
            Thresholds({}, 0.5),
            64_000,
            space=SPACE,
            layouts=wired,
        )
        return surfaces.part(labeller, now=at(), task=prompts.JURISDICTION)

    assert "health" in part(meal, health, wired=layouts).labels
    gone = health.model_copy(update={"lifecycle": Lifecycle(state="retired", reason="settled")})

    later = part(meal, gone, wired=layouts)

    assert any(removal_marker("e-health") in block.content for block in later.blocks)
    assert "health" in later.labels
    assert "health" not in part(meal, gone, wired=None).labels
