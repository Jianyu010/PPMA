"""#1092: a read-only calendar item is never moved or deleted, only added beside.

``eventkit`` senses every calendar but writes only PPMA's own. An event in the user's Gmail
calendar therefore carries ``ppma: false`` and the entry says so in plain words. The Commander
must not issue ``move_block``/``remove_block`` for it, nor offer either as a ``ui.ask`` option:
it adds the new event to PPMA's calendar and lets the user change the original themselves.
"""

import asyncio
from typing import Any

from ppma.core.commander.proposal import CommandProposal
from ppma.core.surface.entry import Claim, EventSource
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

EVENTKIT = "eventkit"
MOVE = "eventkit.move_block"
REMOVE = "eventkit.remove_block"
ADD = "eventkit.add_block"
ITEM = "gmail-event-1"
FACT = "In your Gmail calendar; PPMA can read it but not change it."


def eventkit_manifest() -> AppManifest:
    def tool(name: str, effect: ToolEffect) -> ToolDecl:
        return ToolDecl(
            name=name,
            description=name,
            input_schema={"type": "object", "properties": {}},
            effect=effect,
            reversible=effect is not ToolEffect.DELETE,
        )

    return AppManifest(
        app=EVENTKIT,
        version="1.0.0",
        display_name="Calendar & Reminders",
        tools=(
            tool(ADD, ToolEffect.CREATE),
            tool(MOVE, ToolEffect.UPDATE),
            tool(REMOVE, ToolEffect.DELETE),
        ),
    )


def read_only() -> Any:
    return entry(
        "s1",
        f"Tennis with Alex on Saturday. {FACT}",
        category="commitment",
    ).model_copy(
        update={
            "claim": Claim(
                text=f"Tennis with Alex on Saturday. {FACT}",
                data={"id": ITEM, "changeable": False, "calendar": "Gmail", "ppma": False},
            ),
            "source_app": EVENTKIT,
            "shaped_by": (EventSource(app=EVENTKIT, type="eventkit.event_added"),),
        },
    )


def writable() -> Any:
    item = read_only()
    return item.model_copy(
        update={"claim": Claim(text="Tennis with Alex on Saturday.", data={"id": "ppma-1"})}
    )


async def _wake(commands: list[dict[str, Any]], item: Any = None) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (eventkit_manifest(),))
    await seed(state, SPACE, [entry_delta(item or read_only())])
    agent = FakeAgent({"command.decide": decide(commands=commands)}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke())


def _unmet(proposal: CommandProposal) -> list[tuple[str, str | None]]:
    return [(ref.ref, ref.note) for ref in proposal.basis if ref.kind == "unmet"]


def _tool(type_: str, args: dict[str, Any], about: tuple[str, ...] = ("s1",)) -> dict[str, Any]:
    return command(EVENTKIT, type_, args, about=about)


def test_move_and_remove_of_a_read_only_event_are_dropped_with_the_reason() -> None:
    move = _tool(MOVE, {"id": ITEM, "start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"})
    remove = _tool(REMOVE, {"id": ITEM})
    add = _tool(
        ADD,
        {
            "title": "Meeting with colleague",
            "start": "2026-10-17T10:00:00Z",
            "end": "2026-10-17T11:00:00Z",
        },
    )
    proposal = asyncio.run(_wake([move, remove, add]))

    assert [draft.type for draft in proposal.commands] == [ADD]
    unmet = _unmet(proposal)
    assert [ref for ref, _ in unmet] == [f"{EVENTKIT}.{MOVE}", f"{EVENTKIT}.{REMOVE}"]
    for _, note in unmet:
        assert note is not None
        assert "not change" in note
        assert ADD in note
        assert "move or delete the original" in note


def test_a_move_is_allowed_on_a_changeable_item() -> None:
    move = _tool(
        MOVE,
        {"id": "ppma-1", "start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"},
    )
    proposal = asyncio.run(_wake([move], writable()))
    assert [draft.type for draft in proposal.commands] == [MOVE]
    assert _unmet(proposal) == []


def test_an_ask_that_offers_to_move_or_delete_the_read_only_item_is_dropped() -> None:
    ask = _tool(
        "ui.ask",
        {
            "question": "What should happen to the tennis block?",
            "options": ["Move it", "Delete it"],
        },
    )
    proposal = asyncio.run(_wake([ask]))
    assert proposal.commands == ()
    ((ref, note),) = _unmet(proposal)
    assert ref == f"{EVENTKIT}.ui.ask"
    assert note is not None
    assert "not change" in note
    assert ADD in note
    assert "move or delete the original" in note


def test_an_ask_may_offer_adding_it_and_the_user_changing_the_original() -> None:
    ask = _tool(
        "ui.ask",
        {
            "question": "Add the colleague's meeting to your PPMA calendar?",
            "options": ["Add it to my PPMA calendar", "I'll move the tennis block myself"],
        },
    )
    proposal = asyncio.run(_wake([ask]))
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]
    assert _unmet(proposal) == []


def test_one_hand_over_option_does_not_excuse_another_that_offers_the_change() -> None:
    ask = _tool(
        "ui.ask",
        {
            "question": "What now with the tennis block?",
            "options": ["Move it to 3pm", "I'll move it myself"],
        },
    )
    proposal = asyncio.run(_wake([ask]))
    assert proposal.commands == ()
    assert [ref for ref, _ in _unmet(proposal)] == [f"{EVENTKIT}.ui.ask"]


def test_an_ask_naming_the_item_without_binding_it_is_still_dropped() -> None:
    ask = command(
        EVENTKIT,
        "ui.ask",
        {"question": "Move or delete tennis?", "options": ["Move tennis", "Delete tennis"]},
        about=(),
    )
    proposal = asyncio.run(_wake([ask]))
    assert proposal.commands == ()
    assert [ref for ref, _ in _unmet(proposal)] == [f"{EVENTKIT}.ui.ask"]


def test_a_move_naming_the_item_under_another_argument_is_dropped() -> None:
    move = command(EVENTKIT, MOVE, {"event": ITEM, "start": "2026-10-17T14:00:00Z"}, about=())
    proposal = asyncio.run(_wake([move]))
    assert proposal.commands == ()
    assert [ref for ref, _ in _unmet(proposal)] == [f"{EVENTKIT}.{MOVE}"]


def test_a_plan_may_not_install_a_move_of_a_read_only_item() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (eventkit_manifest(),))
        await seed(state, SPACE, [entry_delta(read_only())])
        plan = {
            "op": "install",
            "plan_id": "shift-tennis",
            "about": ["s1"],
            "steps": [
                {
                    "step_id": "move",
                    "kind": "effect",
                    "at": "2026-10-23T09:00:00+00:00",
                    "command": {"target": EVENTKIT, "type": MOVE, "args": {"id": ITEM}},
                }
            ],
        }
        agent = FakeAgent({"command.decide": decide(plans=[plan])}, clock=clock)
        proposal = await commander(state, agent).wake(SPACE, woke())
        assert proposal.plans == ()
        assert any("not change" in (ref.note or "") for ref in proposal.basis)

    asyncio.run(scenario())


def test_a_question_that_offers_the_change_is_judged_even_with_plain_options() -> None:
    ask = _tool("ui.ask", {"question": "Move the tennis block to 3pm?", "options": ["Yes", "No"]})
    proposal = asyncio.run(_wake([ask]))
    assert proposal.commands == ()


def test_a_bare_modal_does_not_hand_the_change_to_the_user() -> None:
    ask = _tool(
        "ui.ask",
        {"question": "What now with the tennis block?", "options": ["Can you move it to 3pm?"]},
    )
    proposal = asyncio.run(_wake([ask]))
    assert proposal.commands == ()


def test_an_unbound_ask_about_another_item_sharing_the_calendar_name_is_kept() -> None:
    ask = command(
        EVENTKIT,
        "ui.ask",
        {"question": "Move the Gmail dentist visit?", "options": ["Move it", "Keep it"]},
        about=(),
    )
    proposal = asyncio.run(_wake([ask]))
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]


def test_a_question_that_only_reports_what_happened_is_kept() -> None:
    ask = _tool(
        "ui.ask",
        {"question": "Tennis was cancelled. Add the meeting at 3pm?", "options": ["Add it", "No"]},
    )
    proposal = asyncio.run(_wake([ask]))
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]


def test_a_gerund_offer_is_caught_too() -> None:
    ask = _tool("ui.ask", {"question": "What now?", "options": ["Moving it to 3pm", "No"]})
    assert asyncio.run(_wake([ask])).commands == ()
    ask = _tool("ui.ask", {"question": "Deleting the tennis block?", "options": ["Yes", "No"]})
    assert asyncio.run(_wake([ask])).commands == ()


SHARED = "Tennis with Alex on Saturday."
"""One claim text for both namesakes: the name is what a resolver could mistake for identity."""


def _namesakes() -> tuple[Any, Any]:
    """A04's permission half: one name, two entries, two item ids, and two clearances (#1767).

    The two entries say the same words on purpose. A command that finds its target by the name -
    rather than by the entry id it names or the item id it carries - lands on the writable
    namesake and changes an object the Core may not touch, and nothing would say so.
    """
    read_only_namesake = entry("alex_ro", f"{SHARED} {FACT}", category="commitment").model_copy(
        update={
            "claim": Claim(
                text=SHARED,
                data={"id": ITEM, "changeable": False, "calendar": "Gmail", "ppma": False},
            ),
            "source_app": EVENTKIT,
            "shaped_by": (EventSource(app=EVENTKIT, type="eventkit.event_added"),),
        }
    )
    changeable_namesake = entry("alex_rw", SHARED, category="commitment").model_copy(
        update={
            "claim": Claim(text=SHARED, data={"id": "ppma-1"}),
            "source_app": EVENTKIT,
            "shaped_by": (EventSource(app=EVENTKIT, type="eventkit.event_added"),),
        }
    )
    assert read_only_namesake.claim.text == changeable_namesake.claim.text, (
        "the fixture is only about a shared name if the names really are shared"
    )
    return read_only_namesake, changeable_namesake


async def _wake_both(commands: list[dict[str, Any]]) -> CommandProposal:
    """Both namesakes seeded, both named by the wake, so clearance is the only variable."""
    read_only_namesake, changeable_namesake = _namesakes()
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (eventkit_manifest(),))
    await seed(
        state,
        SPACE,
        [entry_delta(read_only_namesake), entry_delta(changeable_namesake)],
    )
    agent = FakeAgent({"command.decide": decide(commands=commands)}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(refs=("alex_ro", "alex_rw")))


def test_a_move_naming_the_read_only_namesake_is_withheld_though_the_other_may_change() -> None:
    # The writable namesake is in the same view and may change. The command names the other one,
    # so its clearance is the one that decides - a resolver that matched on the shared words
    # would hand the move to the namesake that can carry it, and the read-only item would be
    # moved by a command that never named it.
    move = command(
        EVENTKIT,
        MOVE,
        {"id": ITEM, "start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"},
        about=("alex_ro",),
    )
    proposal = asyncio.run(_wake_both([move]))

    assert proposal.commands == ()
    unmet = _unmet(proposal)
    assert [ref for ref, _ in unmet] == [f"{EVENTKIT}.{MOVE}"]
    note = unmet[0][1] or ""
    assert "alex_ro" in note, "the reason names the entry whose clearance withheld it"
    assert "alex_rw" not in note, "the writable namesake is not offered as the way round it"
    assert "not change" in note


def test_a_move_naming_the_changeable_namesake_is_kept() -> None:
    # The counterweight to the test above: the same two entries, the same wake, and a command
    # that names the entry which may change. Clearance is per entry, not per name - withholding
    # this one would be the mirror error, a permission lost rather than borrowed.
    move = command(
        EVENTKIT,
        MOVE,
        {"id": "ppma-1", "start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"},
        about=("alex_rw",),
    )
    proposal = asyncio.run(_wake_both([move]))

    assert [draft.type for draft in proposal.commands] == [MOVE]
    assert _unmet(proposal) == []


def test_a_move_about_the_changeable_namesake_that_carries_the_read_only_item_is_withheld() -> None:
    # The item id is what the change lands on, so it decides: a command that names the entry
    # which may change but carries the read-only item's id is a change to the read-only object.
    # This is the borrowing the row names - the writable namesake's clearance does not travel
    # with the shared name to the item it does not hold.
    move = command(
        EVENTKIT,
        MOVE,
        {"id": ITEM, "start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"},
        about=("alex_rw",),
    )
    proposal = asyncio.run(_wake_both([move]))

    assert proposal.commands == ()
    unmet = _unmet(proposal)
    assert [ref for ref, _ in unmet] == [f"{EVENTKIT}.{MOVE}"]
    note = unmet[0][1] or ""
    assert "alex_ro" in note, "the entry the change would land on is the one named in the reason"


def test_a_change_about_the_read_only_namesake_is_withheld_with_no_item_id_in_its_arguments() -> (
    None
):
    # ``about`` is an identity channel of its own: it names entries by id, so a command that
    # carries no item id still says which object it means. Without this, the item id in the
    # arguments would be the only thing that ever tied a change to an entry, and a model that
    # omitted it would reach the read-only object through the shared name.
    move = command(
        EVENTKIT,
        MOVE,
        {"start": "2026-10-17T14:00:00Z", "end": "2026-10-17T15:00:00Z"},
        about=("alex_ro",),
    )
    proposal = asyncio.run(_wake_both([move]))

    assert proposal.commands == ()
    unmet = _unmet(proposal)
    assert [ref for ref, _ in unmet] == [f"{EVENTKIT}.{MOVE}"]
    note = unmet[0][1] or ""
    assert "alex_ro" in note, "the entry it names is the one that withheld it"
    assert "alex_rw" not in note
