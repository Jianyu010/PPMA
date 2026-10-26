"""ADR-0046 point 6: the read-only guard reads the handle of the app a command targets.

One tennis event, two apps: Google Calendar may not change it, EventKit may. A move through
EventKit with its id goes out; one through Google is withheld with the app to use instead; an
ask may offer moving it, because one app can. An entry where every handle is read-only keeps
#1092's guard.
"""

import asyncio
from typing import Any

from ppma.core.commander.proposal import CommandProposal
from ppma.core.surface.entry import Claim, EventSource, Handle
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from tests.core.commander.helpers import (
    SPACE,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    seed,
    seed_system,
    woke,
)

GCAL_ITEM = "gcal-tennis-1"
EVENTKIT_ITEM = "7A0F6AF9:1DD99D71"
WHEN = {"start": "2026-10-23T15:30:00Z", "end": "2026-10-23T16:30:00Z"}


def _manifest(app: str) -> AppManifest:
    def tool(name: str, effect: ToolEffect) -> ToolDecl:
        return ToolDecl(
            name=name,
            description=name,
            input_schema={"type": "object", "properties": {}},
            effect=effect,
            reversible=True,
        )

    return AppManifest(
        app=app,
        version="1.0.0",
        display_name=app,
        tools=(
            tool(f"{app}.add_block", ToolEffect.CREATE),
            tool(f"{app}.move_block", ToolEffect.UPDATE),
        ),
    )


def _handle(app: str, item_id: str, changeable: bool) -> Handle:
    return Handle(
        app=app,
        item_id=item_id,
        container="Home" if app == "eventkit" else "jianyu010@gmail.com",
        kind="calendar",
        changeable=changeable,
        event_id=f"ev-{app}",
        seen_at=clock(),
    )


def _tennis(eventkit_writable: bool = True) -> Any:
    return entry("s1", "Play tennis with friends 22:15-23:15", category="commitment").model_copy(
        update={
            "claim": Claim(text="Play tennis with friends 22:15-23:15", data={"id": GCAL_ITEM}),
            "source_app": "gcal",
            # Rule 13 (flow policy) would hold gcal's content for eventkit until the owner clears
            # it; that gate is not under test here.
            "shaped_by": (EventSource(app="eventkit", type="eventkit.event_added"),),
            "handles": (
                _handle("gcal", GCAL_ITEM, False),
                _handle("eventkit", EVENTKIT_ITEM, eventkit_writable),
            ),
        }
    )


async def _wake(commands: list[dict[str, Any]], item: Any) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (_manifest("gcal"), _manifest("eventkit")))
    await seed(state, SPACE, [entry_delta(item)])
    agent = FakeAgent({"command.decide": decide(commands=commands)}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke())


def _unmet(proposal: CommandProposal) -> list[tuple[str, str | None]]:
    return [(ref.ref, ref.note) for ref in proposal.basis if ref.kind == "unmet"]


def test_a_move_through_the_writable_app_goes_out_and_the_read_only_one_is_withheld() -> None:
    through_eventkit = command(
        "eventkit", "eventkit.move_block", {"id": EVENTKIT_ITEM, **WHEN}, about=("s1",)
    )
    through_gcal = command("gcal", "gcal.move_block", {"id": GCAL_ITEM, **WHEN}, about=("s1",))
    proposal = asyncio.run(_wake([through_eventkit, through_gcal], _tennis()))

    assert [draft.type for draft in proposal.commands] == ["eventkit.move_block"]
    [(ref, note)] = _unmet(proposal)
    assert ref == "gcal.gcal.move_block"
    assert note is not None
    assert "through gcal" in note
    assert "change it through eventkit instead" in note


def test_an_ask_may_offer_moving_an_item_one_app_can_change() -> None:
    ask = command(
        "eventkit",
        "ui.ask",
        {"question": "Your meeting overlaps tennis.", "options": ["Move tennis to 23:30"]},
        about=("s1",),
    )
    proposal = asyncio.run(_wake([ask], _tennis()))
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]
    assert _unmet(proposal) == []


def test_every_handle_read_only_keeps_the_guard() -> None:
    move = command("eventkit", "eventkit.move_block", {"id": EVENTKIT_ITEM, **WHEN}, about=("s1",))
    proposal = asyncio.run(_wake([move], _tennis(eventkit_writable=False)))
    assert proposal.commands == ()
    [(_, note)] = _unmet(proposal)
    assert note is not None
    assert "move or delete the original themselves" in note


def test_an_ask_to_the_read_only_app_may_offer_what_another_app_can_do() -> None:
    """#1333 F3: outside the owner's space an ask keeps its target; it may still offer the move
    EventKit can make, though Google may not."""
    ask = command(
        "gcal",
        "ui.ask",
        {"question": "Your meeting overlaps tennis.", "options": ["Move tennis to 23:30"]},
        about=("s1",),
    )
    # Shaped by Google, the ask's own target, so rule 13's flow gate is not what is tested.
    google = (EventSource(app="gcal", type="gcal.event_changed"),)
    proposal = asyncio.run(_wake([ask], _tennis().model_copy(update={"shaped_by": google})))
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]
    assert _unmet(proposal) == []
