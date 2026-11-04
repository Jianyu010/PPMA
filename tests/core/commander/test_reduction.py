"""``command.decide`` retried with less surface when the engine is not cleared for it (#447).

The Commander asks over the external surface. A general-only engine cannot see a health entry,
so the ask goes again from the entries it may see, and the decision's basis says it decided with
less context. What the ask carries besides the surface — the entries the wake names, open work's
answers, an event and its attachments — keeps the refusal: those are never dropped to make a
send fit.
"""

from typing import Any

import pytest

from ppma.core.commander import prompts
from ppma.core.commander.commander import Commander
from ppma.core.commander.proposal import CommandProposal
from ppma.core.expiry import ExpiryPolicy
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import EventSource, Lifecycle
from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts, removal_marker
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import EngineTrust, TrustLevel
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.envelope import ResourceRef
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.core.commander.helpers import (
    HEALTH,
    SPACE,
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
    work_delta,
)
from tests.core.ingestor.helpers import message

MEAL = EventSource(app="diet", type="diet.meal_logged")


def _diet_manifest() -> AppManifest:
    meal = EventTypeDecl(
        type="diet.meal_logged", description="A meal.", payload_schema={}, sensitivity="general"
    )
    return AppManifest(app="diet", version="1.0.0", display_name="Diet", emits=(meal,))


def _general_entry() -> Any:
    return entry("g1", "Lunch of 1200 kcal", category="fact").model_copy(
        update={"shaped_by": (MEAL,), "source_app": "diet"}
    )


async def _wake(
    answer: Any,
    *,
    refs: tuple[str, ...] = ("g1",),
    events: tuple[Any, ...] = (),
    layouts: SurfaceLayouts | None = None,
    work: tuple[Any, ...] = (),
    receipt_text: str = "",
) -> tuple[CommandProposal, FakeAgent]:
    """A wake over two health entries and one general entry, behind a general-only engine."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state, (health_manifest(), shell_manifest(), _diet_manifest()), usage={HEALTH: "Health."}
    )
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry("s1")),
            entry_delta(entry("s2", "Sleeps badly")),
            entry_delta(_general_entry()),
            *work,
        ],
    )
    engine = FakeAgent({"command.decide": answer}, clock=clock)
    commander = Commander(
        state,
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        layouts=layouts,
    )
    proposal = await commander.wake(
        SPACE, woke(("surface_change",), refs), events=events, receipt_text=receipt_text
    )
    return proposal, engine


def _sent(agent: FakeAgent) -> str:
    return "\n".join(
        "\n".join([request.question, *(block.content for block in request.context)])
        for request in agent.requests
    )


def _general(item_id: str, words: int = 300) -> Any:
    """A long general entry of the diet app: enough of them outgrow decide's slice budget."""
    text = "Lunch " + " ".join(f"kcal{index}" for index in range(words))
    return entry(item_id, text, category="fact").model_copy(
        update={"shaped_by": (MEAL,), "source_app": "diet", "until": None}
    )


@pytest.mark.anyio
async def test_a_sliced_ask_is_not_refused_over_an_entry_the_slice_leaves_out() -> None:
    """#1244 review F1: past the slice budget, a health entry the part does not carry must not
    make every wake refuse and retry: the stamp covers the part, not the whole surface."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state, (health_manifest(), shell_manifest(), _diet_manifest()), usage={HEALTH: "Health."}
    )
    general = [_general(f"g{n}") for n in range(120)]
    # Too long to fit beside the general entries the part packs first, so the slice leaves it out.
    secret = entry("zz-health", "Sleeps badly " + " ".join(f"note{n}" for n in range(3000)))
    secret = secret.model_copy(update={"until": None})
    await seed(state, SPACE, [entry_delta(item) for item in (*general, secret)])
    engine = FakeAgent({"command.decide": decide(review="Nothing to do.")}, clock=clock)
    commander = Commander(
        state,
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
    )

    proposal = await commander.wake(SPACE, woke(("surface_change",), ("g0",)))

    assert proposal.skipped is None
    assert len(engine.requests) == 1
    assert "zz-health" not in _sent(engine)
    assert [ref for ref in proposal.basis if ref.kind == "withheld"] == []


@pytest.mark.anyio
async def test_the_decide_ask_goes_again_without_the_health_entries() -> None:
    proposal, agent = await _wake(decide(review="Nothing to do."))
    assert proposal.skipped is None
    assert len(agent.requests) == 1, "the refused ask was never sent; only the retry was"
    sent = _sent(agent)
    assert "s1" not in sent
    assert "s2" not in sent
    assert "Resting heart rate" not in sent
    assert "g1" in sent
    refs = [ref for ref in proposal.basis if ref.kind == "withheld"]
    assert refs
    assert all(ref.note == "decided with less context" for ref in refs)
    assert "s1" in refs[0].ref
    assert "s2" in refs[0].ref


@pytest.mark.anyio
async def test_a_wake_about_a_health_entry_is_a_zero_egress_refusal() -> None:
    proposal, agent = await _wake(decide(review="Nothing to do."), refs=("s1",))
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert agent.requests == [], "the entry the wake names is not the Core's to leave out"


@pytest.mark.anyio
async def test_an_event_attachment_keeps_the_refusal() -> None:
    clinical = message(
        resources=(ResourceRef(uri="file:///labs.pdf", mime_type="application/pdf"),)
    )
    proposal, agent = await _wake(decide(review="Nothing to do."), events=(clinical,))
    assert proposal.skipped is not None
    assert agent.requests == []


@pytest.mark.anyio
async def test_the_stable_layout_is_never_reduced() -> None:
    proposal, agent = await _wake(decide(review="Nothing to do."), layouts=SurfaceLayouts())
    assert proposal.skipped is not None
    assert agent.requests == [], "a stable layout is not a rendering of a subset of entries"


@pytest.mark.anyio
async def test_an_open_answer_from_an_app_the_engine_may_not_see_keeps_the_refusal() -> None:
    # The general entry's open work renders the health app's answer, and the wake does not name
    # that work: the answer is the ask's fixed material all the same (#447 review F1).
    answer = work_delta(
        "c1",
        about=["g1"],
        status="answered",
        answer={"status": "executed", "result": {"note": "HbA1c 7.1 percent"}},
    )
    proposal, agent = await _wake(decide(review="Nothing to do."), refs=(), work=(answer,))
    assert proposal.skipped is not None
    assert agent.requests == [], "an answer is never dropped or restamped to make a send fit"


@pytest.mark.anyio
async def test_model_written_receipts_keep_the_refusal() -> None:
    # The receipts are earlier command arguments: model text whose provenance nothing tracks, so
    # a reduced surface cannot be proven to remove what they quote (#447 review F6).
    proposal, agent = await _wake(
        decide(review="Nothing to do."),
        receipt_text="ui.notify: 'Resting heart rate was 52 bpm'",
    )
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert agent.requests == [], "receipts are never carried under a stamp the retry lowered"


async def _wake_after_departure(
    layouts: SurfaceLayouts, *, carried: bool
) -> tuple[CommandProposal, FakeAgent]:
    """Only a general entry on the surface; a health entry has left it. With ``carried`` the
    decide layout's base still holds the health entry's old line (#1387)."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state, (health_manifest(), shell_manifest(), _diet_manifest()), usage={HEALTH: "Health."}
    )
    health = entry("s1")
    # Enough general entries that one departure stays under the flush share (FLUSH_SHARE).
    general = [_general_entry().model_copy(update={"entry_id": f"g{n}"}) for n in range(1, 13)]
    if carried:
        layouts.render(
            SPACE,
            SURFACE_EXTERNAL,
            (health, *general),
            {},
            clock(),
            task=prompts.DECIDE_TASK,
            work_answers=False,
        )
    gone = health.model_copy(update={"lifecycle": Lifecycle(state="retired", reason="settled")})
    await seed(state, SPACE, [entry_delta(gone), *(entry_delta(item) for item in general)])
    engine = FakeAgent({"command.decide": decide(review="Nothing to do.")}, clock=clock)
    commander = Commander(
        state,
        ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)),
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        layouts=layouts,
    )
    proposal = await commander.wake(SPACE, woke(("surface_change",), ("g1",)))
    return proposal, engine


@pytest.mark.anyio
async def test_a_departed_entry_the_layout_still_carries_counts_in_the_decide_labels() -> None:
    """#1387: the removal marker keeps the health entry's old line in the cached base, so the
    ask still carries health material and a general-only engine refuses it (ADR-0033)."""
    layouts = SurfaceLayouts()
    proposal, agent = await _wake_after_departure(layouts, carried=True)
    assert proposal.skipped is not None
    assert proposal.refusal is not None
    assert "health" in proposal.refusal.missing
    assert agent.requests == []
    assert "s1" in layouts.held(SPACE, SURFACE_EXTERNAL, prompts.DECIDE_TASK)


@pytest.mark.anyio
async def test_a_layout_that_never_showed_the_entry_asks_as_before() -> None:
    proposal, agent = await _wake_after_departure(SurfaceLayouts(), carried=False)
    assert proposal.skipped is None
    assert len(agent.requests) == 1
    assert removal_marker("s1") not in _sent(agent)
